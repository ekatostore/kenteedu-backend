"""The fees overview (08/01) and defaulters (08/14), and their CSV exports."""

from datetime import date, timedelta

from django.db.models import Count, F, Max, Q, Sum
from django.utils import timezone

from apps.academics.models import Term

from .. import rules
from ..models import Invoice, Payment, PaymentPlan, Reminder


def _sum(queryset, field: str):
    return rules.money(queryset.aggregate(t=Sum(field))["t"] or 0)


def overview(term: Term, *, today: date | None = None, students=None) -> dict:
    """`students`: only these students' invoices (Multi-Campus: a campus's figures)."""
    today = today or timezone.localdate()
    issued = Invoice.objects.filter(term=term, state=Invoice.State.ISSUED)
    if students is not None:
        issued = issued.filter(student__in=students)
    expected, collected = _sum(issued, "total"), _sum(issued, "paid")
    payments = Payment.objects.filter(invoice__term=term, state=Payment.State.RECORDED)
    if students is not None:
        payments = payments.filter(student__in=students)
    todays = payments.filter(paid_on=today)
    owing = issued.filter(paid__lt=F("total"))
    by_method = {
        row["method"]: row
        for row in payments.values("method").annotate(count=Count("id"), amount=Sum("amount"))
    }
    return {
        "term": term,
        "expected": expected,
        "collected": collected,
        "collected_rate": round(float(100 * collected / expected), 1) if expected else None,
        "outstanding": rules.money(expected - collected),
        "owing_students": owing.values("student").distinct().count(),
        "overdue_students": owing.filter(due_on__lt=today).values("student").distinct().count(),
        "today": _sum(todays, "amount"),
        "today_count": todays.count(),
        "momo_today": todays.filter(method="momo").count(),
        "by_method": [
            {
                "method": key,
                "label": label,
                "count": by_method.get(key, {}).get("count", 0),
                "amount": rules.money(by_method.get(key, {}).get("amount") or 0),
            }
            for key, label in rules.METHODS.items()
        ],
        "by_stage": by_stage(issued),
        "recent": payments.select_related("student", "invoice")[:8],
    }


def by_stage(issued) -> list[dict]:
    """ "Collection by level": KG / Primary / JHS, from each invoice's fee structure."""
    rows: dict[str, dict] = {}
    for invoice in issued.select_related("structure").prefetch_related("structure__levels"):
        name = invoice.structure.name if invoice.structure else "Other"
        row = rows.setdefault(
            name, {"name": name, "expected": rules.ZERO, "collected": rules.ZERO, "students": 0}
        )
        row["expected"] += invoice.total
        row["collected"] += invoice.paid
        row["students"] += 1
    for row in rows.values():
        row["rate"] = (
            round(float(100 * row["collected"] / row["expected"]), 1) if row["expected"] else None
        )
    return sorted(rows.values(), key=lambda r: r["name"])


def _overdue(term: Term | None, today: date):
    queryset = Invoice.objects.filter(
        state=Invoice.State.ISSUED, paid__lt=F("total"), due_on__lt=today
    )
    return queryset.filter(term=term) if term is not None else queryset


def defaulters(term: Term | None, params, *, today: date | None = None, students=None):
    """Invoices with money owing past the due date, most owed first."""
    today = today or timezone.localdate()
    queryset = _overdue(term, today).select_related("student", "term")
    if students is not None:
        queryset = queryset.filter(student__in=students)
    if params.get("class"):
        queryset = queryset.filter(class_name=params["class"])
    if params.get("min_owed"):
        queryset = queryset.annotate(owed=F("total") - F("paid")).filter(
            owed__gte=params["min_owed"]
        )
    if params.get("days_late"):
        queryset = queryset.filter(due_on__lte=today - timedelta(days=int(params["days_late"])))
    if params.get("q"):
        q = params["q"].strip()
        queryset = queryset.filter(
            Q(student__first_name__icontains=q)
            | Q(student__last_name__icontains=q)
            | Q(number__icontains=q)
        )
    queryset = queryset.annotate(
        last_reminder=Max("reminders__created_at"),
        plans_count=Count("plans", filter=Q(plans__deleted_at=None), distinct=True),
    )
    if params.get("promised") in ("1", "true"):
        queryset = queryset.filter(plans_count__gt=0)
    return queryset.order_by(F("paid") - F("total"), "due_on")


def defaulter_summary(term: Term | None, *, today: date | None = None) -> dict:
    today = today or timezone.localdate()
    rows = _overdue(term, today)
    owed = rules.money(
        (rows.aggregate(t=Sum("total"))["t"] or 0) - (rows.aggregate(p=Sum("paid"))["p"] or 0)
    )
    return {
        "students": rows.values("student").distinct().count(),
        "owed": owed,
        "over_30_days": rows.filter(due_on__lt=today - timedelta(days=30)).count(),
        "promised": PaymentPlan.objects.filter(invoice__in=rows)
        .values("invoice")
        .distinct()
        .count(),
        "reminded_today": Reminder.objects.filter(created_at__date=today).count(),
    }


def defaulters_csv_rows(rows, today: date):
    for invoice in rows:
        yield [
            invoice.student.full_name,
            invoice.student.admission_number,
            invoice.class_name,
            invoice.number,
            invoice.term.name,
            f"{invoice.total:.2f}",
            f"{invoice.paid:.2f}",
            f"{invoice.balance:.2f}",
            invoice.due_on.isoformat() if invoice.due_on else "",
            rules.days_late(invoice.due_on, today),
            invoice.last_reminder.date().isoformat() if invoice.last_reminder else "",
        ]


DEFAULTERS_HEADER = [
    "Student",
    "Admission no.",
    "Class",
    "Invoice",
    "Term",
    "Total (GHS)",
    "Paid (GHS)",
    "Balance (GHS)",
    "Due",
    "Days late",
    "Last reminder",
]
PAYMENTS_HEADER = [
    "Receipt",
    "Date",
    "Student",
    "Class",
    "Invoice",
    "Amount (GHS)",
    "Method",
    "Network",
    "Reference",
    "Received by",
    "State",
]
INVOICES_HEADER = [
    "Invoice",
    "Student",
    "Admission no.",
    "Class",
    "Term",
    "Issued",
    "Due",
    "Total (GHS)",
    "Paid (GHS)",
    "Balance (GHS)",
    "Status",
]


def payments_csv_rows(rows):
    for p in rows:
        yield [
            p.receipt_number,
            p.paid_on.isoformat(),
            p.student.full_name,
            p.invoice.class_name,
            p.invoice.number,
            f"{p.amount:.2f}",
            rules.METHODS.get(p.method, p.method),
            rules.NETWORKS.get(p.network, ""),
            p.reference,
            p.received_by.get_full_name() if p.received_by else "",
            p.get_state_display(),
        ]


def invoices_csv_rows(rows, today: date):
    for i in rows:
        yield [
            i.number,
            i.student.full_name,
            i.student.admission_number,
            i.class_name,
            i.term.name,
            i.issued_on.isoformat(),
            i.due_on.isoformat() if i.due_on else "",
            f"{i.total:.2f}",
            f"{i.paid:.2f}",
            f"{i.balance:.2f}",
            rules.STATUSES[
                rules.status(
                    total=i.total, paid=i.paid, due_on=i.due_on, today=today, state=i.state
                )
            ],
        ]

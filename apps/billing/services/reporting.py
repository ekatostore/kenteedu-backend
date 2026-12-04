"""Console figures and lists (02/02 overview, 02/08 tabs): invoice statuses and filters,
the four headline cards, subscriptions, payments and the renewal calendar."""

from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Count, F, Q, Sum
from django.utils import timezone

from apps.tenancy.models import Plan, Subscription

from .. import rules
from ..models import Invoice

ZERO = Decimal("0.00")


def status_of(invoice: Invoice, today: date, held: str = "") -> dict:
    school_held = held if invoice.grace_action_on else ""
    key = rules.invoice_status(
        voided=invoice.state == Invoice.State.VOID,
        trial=invoice.kind == Invoice.Kind.TRIAL,
        total=invoice.total,
        paid=invoice.amount_paid,
        due=invoice.due_on,
        today=today,
        school_held=school_held,
    )
    return {
        "status": key,
        "status_label": rules.INVOICE_STATUSES[key],
        "status_detail": rules.overdue_label(key, invoice.due_on, today),
    }


def filter_status(queryset, key: str, today: date):
    live = queryset.filter(state=Invoice.State.OPEN).exclude(kind=Invoice.Kind.TRIAL)
    unpaid = live.filter(amount_paid__lt=F("total"))
    if key == "void":
        return queryset.filter(state=Invoice.State.VOID)
    if key == "trial":
        return queryset.filter(kind=Invoice.Kind.TRIAL)
    if key == "paid":
        return live.filter(amount_paid__gte=F("total"))
    if key == "overdue":
        return unpaid.filter(due_on__lt=today)
    if key in {"overdue_read_only", "overdue_locked"}:
        held = "read_only" if key == "overdue_read_only" else "lock"
        return unpaid.filter(
            due_on__lt=today, grace_action_on__isnull=False, school__subscription__held=held
        )
    if key == "sent":
        return unpaid.filter(due_on__gte=today, amount_paid=0)
    if key == "part_paid":
        return unpaid.filter(due_on__gte=today, amount_paid__gt=0)
    return queryset


def invoices(params, today: date):
    queryset = Invoice.objects.select_related("school", "plan", "school__subscription")
    search = (params.get("q") or "").strip()
    if search:
        queryset = queryset.filter(
            Q(number__icontains=search)
            | Q(school__name__icontains=search)
            | Q(school__slug__icontains=search)
        )
    if params.get("plan"):
        queryset = queryset.filter(plan__code=params["plan"])
    if params.get("school"):
        queryset = queryset.filter(school__public_id=params["school"])
    if params.get("status") in rules.INVOICE_STATUSES:
        queryset = filter_status(queryset, params["status"], today)
    return queryset.order_by("-issued_on", "-number")


def held_for(invoice: Invoice) -> str:
    subscription = getattr(invoice.school, "subscription", None)
    return subscription.held if subscription else ""


def _sum(queryset, field) -> Decimal:
    return queryset.aggregate(total=Sum(field))["total"] or ZERO


def stats(today: date) -> dict:
    """Billed for the periods under way, how much of it is in, what's outstanding, and the
    yearly plan's share."""
    live = Invoice.objects.filter(state=Invoice.State.OPEN, kind=Invoice.Kind.PERIOD)
    current = live.filter(period_starts_on__lte=today, period_ends_on__gte=today)
    billed = _sum(current, "total")
    collected = _sum(current, "amount_paid")
    unpaid = Invoice.objects.filter(state=Invoice.State.OPEN).exclude(kind=Invoice.Kind.TRIAL)
    unpaid = unpaid.filter(amount_paid__lt=F("total"))
    outstanding = unpaid.aggregate(total=Sum(F("total") - F("amount_paid")))["total"] or ZERO
    yearly = current.filter(plan__per="year")
    return {
        "billed": {"amount": billed, "invoices": current.count()},
        "collected": {
            "amount": collected,
            "percent": int((collected / billed * 100).to_integral_value()) if billed else 0,
        },
        "outstanding": {
            "amount": rules.money(outstanding),
            "schools": unpaid.values("school").distinct().count(),
        },
        "yearly_revenue": {
            "amount": _sum(yearly, "total"),
            "schools": yearly.values("school").distinct().count(),
        },
    }


def subscriptions(params):
    queryset = Subscription.objects.select_related("school", "plan", "next_plan").exclude(
        school__deleted_at__isnull=False
    )
    search = (params.get("q") or "").strip()
    if search:
        queryset = queryset.filter(
            Q(school__name__icontains=search) | Q(school__slug__icontains=search)
        )
    if params.get("plan"):
        queryset = queryset.filter(plan__code=params["plan"])
    if params.get("status") in Subscription.Status.values:
        queryset = queryset.filter(status=params["status"])
    return queryset.order_by("renews_on", "school__name")


def balance_by_school(school_ids) -> dict[int, Decimal]:
    rows = (
        Invoice.objects.filter(school_id__in=school_ids, state=Invoice.State.OPEN)
        .exclude(kind=Invoice.Kind.TRIAL)
        .filter(amount_paid__lt=F("total"))
        .values("school_id")
        .annotate(owed=Sum(F("total") - F("amount_paid")))
    )
    return {row["school_id"]: rules.money(row["owed"]) for row in rows}


def renewals(start: date, end: date, today: date) -> list[dict]:
    """Subscriptions renewing between two dates, with the next period's invoice if issued
    (Upcoming renewals on 02/02, Renewal calendar on 02/08)."""
    subs = (
        Subscription.objects.select_related("school", "plan", "next_plan")
        .filter(renews_on__range=(start, end))
        .exclude(status=Subscription.Status.CANCELLED)
        .order_by("renews_on", "school__name")
    )
    rows = []
    for sub in subs:
        next_start = sub.renews_on + timedelta(days=1)
        invoice = (
            Invoice.objects.filter(
                school_id=sub.school_id, kind=Invoice.Kind.PERIOD, period_starts_on=next_start
            )
            .exclude(state=Invoice.State.VOID)
            .first()
        )
        # An unpaid invoice for the period now ending also counts as overdue.
        late = (
            Invoice.objects.filter(
                school_id=sub.school_id,
                kind=Invoice.Kind.PERIOD,
                state=Invoice.State.OPEN,
                due_on__lt=today,
                amount_paid__lt=F("total"),
            )
            .order_by("due_on")
            .first()
        )
        shown = late or invoice
        key = status_of(shown, today, sub.held)["status"] if shown else None
        plan = shown.plan if shown and shown.plan else sub.renewal_plan
        rows.append(
            {
                "school": {
                    "id": str(sub.school.public_id),
                    "name": sub.school.name,
                    "slug": sub.school.slug,
                },
                "plan": {"code": plan.code, "label": plan.label, "per": plan.per},
                "renews_on": sub.renews_on,
                "amount": shown.balance if shown else None,
                "invoice": shown.number if shown else None,
                "status": rules.renewal_status(key),
                "status_label": rules.RENEWAL_STATUSES[rules.renewal_status(key)],
            }
        )
    return rows


def overview(today: date | None = None) -> dict:
    today = today or timezone.localdate()
    figures = stats(today)
    coming = renewals(today, today + timedelta(days=30), today)
    mix = (
        Subscription.objects.exclude(status=Subscription.Status.CANCELLED)
        .exclude(school__status__in=["draft", "archived"])
        .values("plan__code", "plan__label")
        .annotate(schools=Count("id"))
        .order_by("plan__label")
    )
    students = (
        Subscription.objects.exclude(status=Subscription.Status.CANCELLED)
        .filter(school__status__in=["trial", "active", "read_only"])
        .aggregate(total=Sum("students_billed"))["total"]
        or 0
    )
    return {
        "revenue_this_term": {
            "amount": figures["billed"]["amount"],
            "collected_percent": figures["collected"]["percent"],
        },
        "renewals_30_days": {
            "count": len(coming),
            "due": rules.money(sum((r["amount"] or ZERO) for r in coming)),
        },
        "upcoming_renewals": coming[:5],
        "plan_mix": [
            {"code": row["plan__code"], "label": row["plan__label"], "schools": row["schools"]}
            for row in mix
        ],
        "students_billed": students,
    }


def plan_school_counts() -> dict[int, int]:
    rows = (
        Subscription.objects.exclude(status=Subscription.Status.CANCELLED)
        .exclude(school__status__in=["draft", "archived"])
        .values("plan_id")
        .annotate(n=Count("id"))
    )
    return {row["plan_id"]: row["n"] for row in rows}


def plans_in_use() -> list[Plan]:
    return list(Plan.objects.all())

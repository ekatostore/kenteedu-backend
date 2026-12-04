"""Invoices (screens 08/01, 08/12): preview a term's bills, generate them (a background job,
safe to run twice), carry earlier unpaid balances forward, list, cancel and add late fees."""

from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal

from django.db import IntegrityError
from django.db.models import F, Q, Sum
from django.utils import timezone

from apps.academics.models import Term
from apps.audit.services import record_event
from apps.core.errors import ApiError, Conflict
from apps.tenancy.context import atomic

from .. import rules
from ..models import FeeStructure, Invoice, InvoiceLine, Payment
from . import common, discounts


@dataclass
class Planned:
    student: object
    class_name: str
    lines: list[rules.Line]
    carried_from: list[Invoice] = field(default_factory=list)

    @property
    def total(self) -> Decimal:
        return rules.total(self.lines)


def _items(structure: FeeStructure) -> list[rules.Item]:
    return [
        rules.Item(i.pk, i.name, i.amount, i.required, i.who_pays, i.is_tuition)
        for i in structure.items.all()
    ]


def _open_balances(student_ids, term: Term) -> dict[int, list[Invoice]]:
    """Earlier terms' issued invoices that still have money owing."""
    found: dict[int, list[Invoice]] = {}
    earlier = Invoice.objects.filter(
        student_id__in=student_ids, state=Invoice.State.ISSUED, term__starts_on__lt=term.starts_on
    )
    for invoice in earlier.order_by("issued_on"):
        if invoice.balance > rules.ZERO:
            found.setdefault(invoice.student_id, []).append(invoice)
    return found


def plan(
    term: Term,
    structure: FeeStructure,
    *,
    carry: bool = True,
    skip_billed: bool = True,
    transport: bool = False,
    hostel: bool = False,
) -> list[Planned]:
    """Each student's bill under a structure, without saving anything."""
    pairs = common.billable_students(term, structure.levels.all())
    if structure.campus_id:  # Multi-Campus: only that campus's classes
        pairs = [(s, e) for s, e in pairs if e.school_class.campus_id == structure.campus_id]
    if skip_billed:
        billed = set(
            Invoice.objects.filter(term=term, state=Invoice.State.ISSUED).values_list(
                "student_id", flat=True
            )
        )
        pairs = [(s, e) for s, e in pairs if s.pk not in billed]
    if not pairs:
        return []
    ids = [s.pk for s, _ in pairs]
    items = _items(structure)
    names = {i.name.lower(): i.id for i in items}
    opted = common.opt_ins(ids)
    # With Transport on, the bus fee follows the riders, at their route's fare.
    riders = common.bus_riders(term, ids) if transport else {}
    # With the Hostel on, the boarding fee follows the beds, at their hostel's fee.
    beds = common.boarders(term, ids) if hostel else {}
    heads = common.family_heads(term)
    staff_kids = common.staff_children()
    members = discounts.approved_members(term)
    active = [d for d in discounts.for_term(term) if d.rule != "early_payment"]
    balances = _open_balances(ids, term) if carry else {}
    planned = []
    for student, enrollment in pairs:
        chosen = {names[n] for n in opted.get(student.pk, set()) if n in names}
        old = balances.get(student.pk, [])
        own_items = items
        fare = riders.get(student.pk)
        if fare is not None:
            own_items = [
                replace(i, amount=fare) if i.who_pays == "transport" else i for i in own_items
            ]
        boarding = beds.get(student.pk)
        if boarding is not None:
            own_items = [
                replace(i, amount=boarding) if i.who_pays == "boarders" else i for i in own_items
            ]
        lines = rules.bill(
            own_items,
            opted=chosen,
            rides_bus=student.pk in riders,
            boards=student.pk in beds,
            first_in_family=student.pk in heads,
            reductions=discounts.reductions(
                student.pk,
                term,
                heads=heads,
                staff_kids=staff_kids,
                members=members,
                active=active,
                sibling_allowed=structure.sibling_discount,
            ),
            carried=sum((i.balance for i in old), rules.ZERO),
        )
        planned.append(Planned(student, enrollment.school_class.name, lines, old))
    return planned


def preview(term: Term, *, transport: bool = False, hostel: bool = False) -> dict:
    """The "Generate invoices" panel: per active structure, how many students and how much."""
    groups = []
    for structure in FeeStructure.objects.filter(
        term=term, status=FeeStructure.Status.ACTIVE
    ).prefetch_related("levels", "items"):
        bills = plan(term, structure, transport=transport, hostel=hostel)
        discount_total = sum(
            (-ln.amount for b in bills for ln in b.lines if ln.kind == "discount"), rules.ZERO
        )
        groups.append(
            {
                "structure": structure,
                "levels": [lv.name for lv in structure.levels.all()],
                "students": len(bills),
                "per_student": _per_student(structure),
                "total": rules.total(ln for b in bills for ln in b.lines),
                "discounts": rules.money(discount_total),
                "with_discount": sum(
                    1 for b in bills if any(ln.kind == "discount" for ln in b.lines)
                ),
                "carried": sum(1 for b in bills if b.carried_from),
            }
        )
    already = Invoice.objects.filter(term=term, state=Invoice.State.ISSUED).count()
    return {
        "term": term,
        "groups": groups,
        "already_invoiced": already,
        "students": sum(g["students"] for g in groups),
        "total": rules.money(sum((g["total"] for g in groups), rules.ZERO)),
    }


def _per_student(structure: FeeStructure) -> Decimal:
    return rules.money(
        sum(
            (
                i.amount
                for i in structure.items.all()
                if i.required and i.who_pays in ("all", "family")
            ),
            rules.ZERO,
        )
    )


def _save(term: Term, structure: FeeStructure, bill: Planned, *, by) -> Invoice:
    invoice = Invoice.objects.create(
        number=common.invoice_number(),
        student=bill.student,
        term=term,
        structure=structure,
        class_name=bill.class_name,
        issued_on=timezone.localdate(),
        due_on=structure.due_on or term.starts_on,
        total=bill.total,
        created_by=by,
    )
    InvoiceLine.objects.bulk_create(
        [
            InvoiceLine(
                invoice=invoice,
                description=ln.description,
                amount=ln.amount,
                kind=ln.kind,
                fee_item_id=ln.item_id,
                discount_id=ln.discount_id,
            )
            for ln in bill.lines
        ]
    )
    for old in bill.carried_from:
        old.state = Invoice.State.CARRIED
        old.carried_to = invoice
        old.save(update_fields=["state", "carried_to", "updated_at"])
    return invoice


def _module_on(school, key: str) -> bool:
    """The request's school route has enabled_modules; a background job has the School."""
    modules = getattr(school, "enabled_modules", None)
    if modules is None:
        modules = getattr(school, "allowed_modules", None) or []
    return key in modules


def generate(school, term: Term, *, carry: bool = True, send: bool = True, by=None) -> dict:
    """Make the missing invoices for every active structure. Students already billed this
    term are skipped, so running it again only fills gaps."""
    made: list[Invoice] = []
    for structure in FeeStructure.objects.filter(
        term=term, status=FeeStructure.Status.ACTIVE
    ).prefetch_related("levels", "items"):
        for bill in plan(
            term,
            structure,
            carry=carry,
            transport=_module_on(school, "transport"),
            hostel=_module_on(school, "hostel"),
        ):
            try:
                with atomic():
                    if Invoice.objects.filter(
                        student=bill.student, term=term, state=Invoice.State.ISSUED
                    ).exists():
                        continue
                    made.append(_save(term, structure, bill, by=by))
            except IntegrityError:  # another run billed this student a moment ago
                continue
    sent = 0
    if send:
        for invoice in made:
            sent += send_invoice(school, invoice)
    record_event(
        "fees.invoices_generated",
        actor=by,
        summary=f"{term.name}: {len(made)} invoices",
        metadata={"term": term.pk},
    )
    return {
        "created": len(made),
        "sent": sent,
        "total": str(rules.money(sum((i.total for i in made), rules.ZERO))),
    }


def values(invoice: Invoice) -> dict:
    return {
        "class": invoice.class_name,
        "term": invoice.term.name,
        "invoice_number": invoice.number,
        "balance": rules.ghs(invoice.balance),
        "due_date": f"{invoice.due_on.day} {invoice.due_on:%b %Y}" if invoice.due_on else "",
    }


def send_invoice(school, invoice: Invoice) -> int:
    from apps.communication.services.outbox import tell_guardian

    told = tell_guardian(
        school,
        invoice.student,
        "invoice_issued",
        values(invoice),
        key=f"fees.invoice:{invoice.pk}",
        event=None,
        link=f"/parent/fees/{invoice.public_id}",
    )
    if told.sms or told.email or told.app:
        invoice.sent_at = timezone.now()
        invoice.save(update_fields=["sent_at", "updated_at"])
        return 1
    return 0


def recompute(invoice: Invoice) -> Invoice:
    invoice.total = rules.money(invoice.lines.aggregate(t=Sum("amount"))["t"] or 0)
    invoice.paid = rules.money(
        invoice.payments.filter(state=Payment.State.RECORDED).aggregate(t=Sum("amount"))["t"] or 0
    )
    invoice.save(update_fields=["total", "paid", "updated_at"])
    return invoice


def cancel(invoice: Invoice, *, reason: str, by=None, request=None) -> Invoice:
    if invoice.state != Invoice.State.ISSUED:
        raise Conflict("Only issued invoices can be cancelled.", code="not_issued")
    if invoice.payments.filter(state=Payment.State.RECORDED).exists():
        raise Conflict(
            "Payments have been recorded on this invoice. Reverse them first.", code="has_payments"
        )
    if not reason.strip():
        raise ApiError(
            "Say why the invoice is cancelled.",
            code="invalid",
            extra={"reason": ["Give a reason."]},
        )
    with atomic():
        invoice.state = Invoice.State.CANCELLED
        invoice.save(update_fields=["state", "updated_at"])
        # Balances it carried forward are owed on their own invoices again.
        Invoice.objects.filter(carried_to=invoice).update(
            state=Invoice.State.ISSUED, carried_to=None
        )
        record_event(
            "fees.invoice_cancelled",
            actor=by,
            target=invoice,
            summary=f"{invoice.number}: {reason.strip()}",
            request=request,
        )
    return invoice


def status_of(invoice: Invoice, today: date | None = None) -> str:
    return rules.status(
        total=invoice.total,
        paid=invoice.paid,
        due_on=invoice.due_on,
        today=today or timezone.localdate(),
        state=invoice.state,
    )


def search(queryset, params, *, today: date | None = None):
    """Filters on the invoices list: term, status, class, level, search."""
    today = today or timezone.localdate()
    if params.get("term"):
        queryset = queryset.filter(term__public_id=params["term"])
    if params.get("class"):
        queryset = queryset.filter(class_name=params["class"])
    if params.get("q"):
        # Each word must match somewhere: "Serwaa", "Deborah Mensah", "Mensah JHS 1B"
        # and "INV-2026-0011" all find Deborah Serwaa Mensah's invoice.
        words = Q()
        for word in params["q"].split()[:5]:
            words &= (
                Q(number__icontains=word)
                | Q(student__first_name__icontains=word)
                | Q(student__middle_name__icontains=word)
                | Q(student__last_name__icontains=word)
                | Q(student__admission_number__icontains=word)
                | Q(class_name__icontains=word)
            )
        queryset = queryset.filter(words)
    wanted = params.get("status")
    if wanted in ("cancelled", "carried"):
        return queryset.filter(state=wanted)
    if wanted:
        issued = queryset.filter(state=Invoice.State.ISSUED)
        owing = issued.filter(paid__lt=F("total"))
        return {
            "paid": issued.filter(paid__gte=F("total")),
            "overdue": owing.filter(due_on__lt=today),
            "part_paid": owing.filter(paid__gt=0).exclude(due_on__lt=today),
            "unpaid": owing.filter(paid=0).exclude(due_on__lt=today),
            "owing": owing,
        }.get(wanted, queryset)
    return queryset


def add_late_fees(today: date | None = None) -> int:
    """Daily: once an invoice is past due with money owing, add its structure's late fee."""
    today = today or timezone.localdate()
    due = Invoice.objects.select_related("structure").filter(
        state=Invoice.State.ISSUED,
        late_fee_added=False,
        due_on__lt=today,
        paid__lt=F("total"),
        structure__late_fee__gt=0,
    )
    added = 0
    for invoice in due:
        with atomic():
            InvoiceLine.objects.create(
                invoice=invoice,
                description="Late payment fee",
                amount=rules.money(invoice.structure.late_fee),
                kind="late_fee",
            )
            invoice.late_fee_added = True
            invoice.save(update_fields=["late_fee_added", "updated_at"])
            recompute(invoice)
            added += 1
    return added


def for_guardian(account):
    """A parent's children's invoices."""
    from apps.people.models import StudentGuardian

    children = StudentGuardian.objects.filter(guardian__account=account).values("student_id")
    return Invoice.objects.filter(student_id__in=children).exclude(state=Invoice.State.CANCELLED)

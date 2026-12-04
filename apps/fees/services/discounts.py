"""Discounts & scholarships (screen 08/13). Automatic rules (sibling, staff child, early
payment) apply to whoever qualifies; scholarships and bursaries to chosen students.

Approval: a discount the fees office (anyone but a School Admin) adds, of any kind, applies
to nobody until a School Admin approves it; so does a change to how much it takes off, and
each student they add to a scholarship. What a School Admin adds or changes applies at once."""

from django.db.models import Count, Q, Sum
from django.utils import timezone

from apps.academics.models import Term
from apps.audit.services import record_event
from apps.core.errors import ApiError
from apps.tenancy.context import atomic

from .. import rules
from ..models import Discount, DiscountMember, InvoiceLine

FIELDS = (
    "name",
    "rule",
    "kind",
    "value",
    "applies_to",
    "from_term",
    "until_term",
    "early_until",
    "active",
)
# Changing any of these on an approved discount needs approving again.
MONEY_FIELDS = {"rule", "kind", "value", "applies_to", "from_term", "until_term", "early_until"}
APPROVERS = {"super_admin", "school_admin"}


def can_approve(account) -> bool:
    return account.role.key in APPROVERS


def _check(data: dict) -> None:
    kind, value = data.get("kind", "percent"), data.get("value")
    if value is not None and (value <= 0 or (kind == "percent" and value > 100)):
        raise ApiError(
            "A percentage is from 0 to 100; an amount is above zero.",
            code="invalid",
            extra={"value": ["Check the value."]},
        )
    if data.get("rule") == "early_payment" and not data.get("early_until"):
        raise ApiError(
            "Give the date the early-payment discount ends.",
            code="invalid",
            extra={"early_until": ["Choose a date."]},
        )
    start, end = data.get("from_term"), data.get("until_term")
    if start and end and end.starts_on < start.starts_on:
        raise ApiError("“Until” can’t be before “From”.", code="invalid")


def save(
    data: dict, *, discount: Discount | None = None, account, request=None, school=None
) -> Discount:
    merged = {f: data.get(f, getattr(discount, f) if discount else None) for f in FIELDS}
    _check(merged)
    approver = can_approve(account)
    new = discount is None
    with atomic():
        if discount is None:
            discount = Discount(created_by=account.user)
        changed = new or any(
            field in data and data[field] != getattr(discount, field) for field in MONEY_FIELDS
        )
        for field in FIELDS:
            if field in data:
                setattr(discount, field, data[field])
        if approver and new:
            discount.approved_at, discount.approved_by = timezone.now(), account.user
        elif not approver and changed:
            discount.needs_approval = True
            discount.awaiting_approval = True
            discount.approved_at, discount.approved_by = None, None
        discount.save()
        added = 0
        if "students" in data and discount.rule == "manual":
            added = set_members(discount, data["students"], account=account)
        record_event(
            "fees.discount_saved",
            actor=account.user,
            target=discount,
            summary=f"{discount.name} · {describe(discount)}"
            + (" · waiting for approval" if discount.awaiting_approval else ""),
            request=request,
        )
    if school is not None and not approver and (changed or added):
        _tell_approvers(school, discount, account, new=new)
    return discount


def _tell_approvers(school, discount: Discount, account, *, new: bool) -> None:
    from apps.access.models import SchoolAccount
    from apps.communication.services import notify as notifier
    from apps.notifications.events import DISCOUNT_APPROVAL

    approvers = SchoolAccount.objects.select_related("user", "role").filter(
        role__key__in=APPROVERS, status=SchoolAccount.Status.ACTIVE
    )
    notifier.notify(
        school,
        DISCOUNT_APPROVAL,
        accounts=list(approvers),
        title=f"Discount to approve · {discount.name}",
        body=f"{account.user.full_name} {'added' if new else 'changed'} it: {describe(discount)}",
        link=f"/fees/discounts?discount={discount.public_id}",
        action_label="Review",
        dedupe=f"discount_waiting:{discount.public_id}:{discount.updated_at.isoformat()}",
    )


def set_members(discount: Discount, students, *, account) -> int:
    """Returns how many students were added (waiting for approval unless a School Admin
    added them)."""
    approved_now = can_approve(account)
    keep = {s.pk for s in students}
    discount.members.exclude(student_id__in=keep).delete()
    have = set(discount.members.values_list("student_id", flat=True))
    DiscountMember.objects.bulk_create(
        [
            DiscountMember(
                discount=discount,
                student=s,
                approved_at=timezone.now() if approved_now else None,
                approved_by=account.user if approved_now else None,
            )
            for s in students
            if s.pk not in have
        ]
    )
    return len([s for s in students if s.pk not in have])


def approve(discount: Discount, *, account, request=None, school=None) -> int:
    """Approve the discount and any students waiting on it. Returns how many students were
    approved (1 for a discount without students)."""
    if not can_approve(account):
        raise ApiError(
            "Discounts are approved by the head teacher (a School Admin).",
            code="permission_denied",
            status=403,
        )
    was_waiting = discount.awaiting_approval
    with atomic():
        count = discount.members.filter(approved_at__isnull=True).update(
            approved_at=timezone.now(), approved_by=account.user
        )
        if was_waiting:
            discount.awaiting_approval = False
            discount.approved_at, discount.approved_by = timezone.now(), account.user
            discount.save(
                update_fields=["awaiting_approval", "approved_at", "approved_by", "updated_at"]
            )
        record_event(
            "fees.discount_approved",
            actor=account.user,
            target=discount,
            summary=f"{discount.name} · {count} students",
            request=request,
        )
    maker = discount.created_by
    if school is not None and (count or was_waiting) and maker and maker.pk != account.user.pk:
        from apps.access.models import SchoolAccount
        from apps.communication.services import notify as notifier
        from apps.notifications.events import DISCOUNT_APPROVAL

        found = SchoolAccount.objects.filter(user=maker).first()
        if found is not None:
            notifier.notify(
                school,
                DISCOUNT_APPROVAL,
                accounts=[found],
                title=f"Discount approved · {discount.name}",
                body=f"{account.user.full_name} approved it: {describe(discount)}",
                link=f"/fees/discounts?discount={discount.public_id}",
                action_label="Open",
                dedupe=f"discount_approved:{discount.public_id}:{timezone.now().isoformat()}",
            )
    return count or (1 if was_waiting else 0)


def describe(discount: Discount) -> str:
    """ "10%", "50% tuition", "GH₵ 500", "5% before 15 Jan"."""
    value = (
        f"{discount.value.normalize():f}%"
        if discount.kind == "percent"
        else rules.cedis(discount.value).replace(".00", "")
    )
    if discount.applies_to == "tuition":
        value += " tuition"
    if discount.rule == "early_payment" and discount.early_until:
        value += f" before {discount.early_until.day} {discount.early_until:%b}"
    return value


def in_term(discount: Discount, term: Term) -> bool:
    if not discount.active or discount.awaiting_approval:
        return False
    if discount.from_term and term.starts_on < discount.from_term.starts_on:
        return False
    return not (discount.until_term and term.starts_on > discount.until_term.starts_on)


def for_term(term: Term) -> list[Discount]:
    return [
        d for d in Discount.objects.select_related("from_term", "until_term") if in_term(d, term)
    ]


def reductions(
    student_id: int,
    term: Term,
    *,
    heads: set[int],
    staff_kids: set[int],
    members: dict[int, list[Discount]],
    active: list[Discount],
    sibling_allowed: bool,
) -> list[rules.Reduction]:
    """The discounts a student gets on a term's invoice (early payment comes at payment)."""
    chosen = []
    for discount in active:
        if (discount.rule == "sibling" and sibling_allowed and student_id not in heads) or (
            discount.rule == "staff_child" and student_id in staff_kids
        ):
            chosen.append(discount)
    chosen += members.get(student_id, [])
    return [rules.Reduction(d.pk, d.name, d.kind, d.value, d.applies_to) for d in chosen]


def approved_members(term: Term) -> dict[int, list[Discount]]:
    found: dict[int, list[Discount]] = {}
    for member in DiscountMember.objects.select_related(
        "discount__from_term", "discount__until_term"
    ).filter(approved_at__isnull=False, discount__rule="manual", discount__deleted_at__isnull=True):
        if in_term(member.discount, term):
            found.setdefault(member.student_id, []).append(member.discount)
    return found


def early_payment(term: Term) -> Discount | None:
    return next((d for d in for_term(term) if d.rule == "early_payment"), None)


def overview(term: Term) -> dict:
    lines = InvoiceLine.objects.filter(kind="discount", invoice__term=term, invoice__state="issued")
    students = lines.values("invoice__student").distinct().count()
    from apps.people.models import Student

    everyone = Student.objects.filter(status=Student.Status.ACTIVE).count()
    rows = Discount.objects.annotate(
        students=Count(
            "lines__invoice__student", filter=Q(lines__invoice__term=term), distinct=True
        ),
        waiting=Count("members", filter=Q(members__approved_at__isnull=True), distinct=True),
        chosen=Count("members", distinct=True),
    )
    return {
        "students_with_discount": students,
        "share_of_students": round(100 * students / everyone, 1) if everyone else None,
        "value_this_term": rules.money(-(lines.aggregate(t=Sum("amount"))["t"] or 0)),
        "scholarships": DiscountMember.objects.filter(
            discount__rule="manual", discount__deleted_at__isnull=True
        ).count(),
        # Students waiting on a scholarship, plus discounts waiting themselves.
        "waiting_approval": DiscountMember.objects.filter(
            approved_at__isnull=True, discount__deleted_at__isnull=True
        ).count()
        + Discount.objects.filter(awaiting_approval=True).exclude(rule="manual").count(),
        "rows": rows,
    }

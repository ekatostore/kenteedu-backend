"""Issuing invoices: a subscription period, a trial (GH₵ 0), or a hand-made one (add-ons,
data migration). Replacing one with another plan, voiding, and reminders."""

from datetime import date, timedelta
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from apps.core.errors import ApiError, Conflict
from apps.core.models import next_reference
from apps.tenancy import pricing
from apps.tenancy.models import Plan, Subscription

from .. import rules, school_data
from ..models import AddOn, BillingPolicy, Invoice, InvoiceLine, SubscriptionAddOn
from . import common

INVOICE_PREFIX = "KE"


def _number() -> str:
    return next_reference(INVOICE_PREFIX, using="default")


def taxes() -> list[tuple[str, Decimal]]:
    return [(name, Decimal(percent)) for name, percent in BillingPolicy.current().taxes()]


def _applies(addon: AddOn, plan: Plan) -> bool:
    if addon.applies_to == "all":
        return True
    if addon.applies_to == "none":
        return True  # a one-off, whatever the plan
    return addon.applies_to == ("term" if plan.per == "term" else "yearly")


def addon_charges(school, plan: Plan, period: rules.Period) -> tuple[list, list]:
    """(charges for the bill, one-off rows to mark billed)."""
    charges, once = [], []
    rows = (
        SubscriptionAddOn.objects.select_related("addon")
        .filter(school=school, billed_on__isnull=True)
        .order_by("created_at")
    )
    for row in rows:
        if not _applies(row.addon, plan):
            continue
        quantity = rules.addon_quantity(row.addon.charge, period, row.quantity)
        if quantity <= 0:
            continue
        charges.append(rules.AddOnCharge(row.addon.name, quantity, row.addon.price))
        if row.addon.charge == "once":
            once.append(row)
    return charges, once


def plan_bill(
    subscription: Subscription,
    plan: Plan,
    period: rules.Period,
    *,
    students: int,
    counted_on: date,
    credit=rules.ZERO,
    credit_label: str = "",
) -> tuple[rules.Bill, list]:
    label, percent = pricing.DISCOUNTS.get(subscription.discount, ("", 0))
    charges, once = addon_charges(subscription.school, plan, period)
    bill = rules.build_bill(
        plan_label=plan.label,
        price_per_student=plan.price_per_student,
        students=students,
        period_label=period.label,
        counted_on=counted_on,
        minimum=plan.minimum_charge,
        discount_percent=percent,
        discount_label=label,
        addons=charges,
        credit=credit,
        credit_label=credit_label or "Credit from an earlier invoice",
        tax_lines=taxes(),
    )
    return bill, once


def _save(invoice: Invoice, bill: rules.Bill) -> Invoice:
    invoice.subtotal, invoice.tax = bill.subtotal, bill.tax
    invoice.credit, invoice.total = bill.credit, bill.total
    invoice.save()
    InvoiceLine.objects.bulk_create(
        InvoiceLine(invoice=invoice, position=i, **line.as_dict())
        for i, line in enumerate(bill.lines)
    )
    return invoice


def open_period_invoice(school, starts_on: date) -> Invoice | None:
    return Invoice.objects.filter(
        school=school,
        kind=Invoice.Kind.PERIOD,
        state=Invoice.State.OPEN,
        period_starts_on=starts_on,
    ).first()


def period_for(subscription: Subscription, plan: Plan, *, after: date) -> rules.Period:
    return rules.next_period(plan.per, school_data.terms(subscription.school), after=after)


def next_period(
    subscription: Subscription, plan: Plan | None = None, *, today: date | None = None
) -> rules.Period:
    """The period after the current one (or a new school's first, from today)."""
    plan = plan or subscription.renewal_plan
    if subscription.renews_on:
        after = subscription.renews_on
    elif subscription.trial_ends_on:
        after = subscription.trial_ends_on
    else:
        after = max(subscription.starts_on, today or timezone.localdate()) - timedelta(days=1)
    return period_for(subscription, plan, after=after)


def issue_period(
    subscription: Subscription,
    period: rules.Period,
    *,
    plan: Plan | None = None,
    students: int | None = None,
    today: date | None = None,
    by=None,
    send: bool = True,
    credit=rules.ZERO,
    credit_label: str = "",
) -> Invoice:
    """The invoice for `period`. Safe to call twice: an open one is returned as it is."""
    school = subscription.school
    plan = plan or subscription.renewal_plan
    today = today or timezone.localdate()
    existing = open_period_invoice(school, period.starts_on)
    if existing is not None:
        return existing
    counted = school_data.active_students(school) if students is None else students
    try:
        return _issue(
            subscription,
            period,
            plan=plan,
            students=counted,
            today=today,
            by=by,
            send=send,
            credit=credit,
            credit_label=credit_label,
        )
    except IntegrityError:
        # Issued by another request a moment ago (the unique constraint on open invoices).
        existing = open_period_invoice(school, period.starts_on)
        if existing is None:
            raise
        return existing


def _issue(subscription, period, *, plan, students, today, by, send, credit, credit_label):
    school = subscription.school
    counted = students
    with transaction.atomic(using="default"):
        existing = open_period_invoice(school, period.starts_on)
        if existing is not None:
            return existing
        bill, once = plan_bill(
            subscription,
            plan,
            period,
            students=counted,
            counted_on=today,
            credit=credit,
            credit_label=credit_label,
        )
        due = rules.due_on(period, today)
        invoice = _save(
            Invoice(
                number=_number(),
                school=school,
                kind=Invoice.Kind.PERIOD,
                plan=plan,
                period_label=period.label,
                period_starts_on=period.starts_on,
                period_ends_on=period.ends_on,
                period_terms=period.terms,
                period_estimated=period.estimated,
                students=counted,
                students_counted_on=today,
                issued_on=today,
                due_on=due,
                grace_ends_on=rules.grace_ends_on(due, plan.grace_days),
                billed_to=common.billed_to(school),
                created_by=by,
            ),
            bill,
        )
        for row in once:
            row.billed_on = invoice
            row.save(update_fields=["billed_on", "updated_at"])
        common.event(
            invoice, "issued", "Invoice issued and emailed" if send else "Invoice issued", by=by
        )
        if send:
            common.after_commit(lambda: _send(invoice.pk, "issued"))
    return invoice


def ensure_trial_invoice(subscription: Subscription) -> Invoice | None:
    """The GH₵ 0 'Trial' row on Subscriptions & invoices (02/08)."""
    if not subscription.trial_ends_on:
        return None
    school = subscription.school
    found = Invoice.objects.filter(school=school, kind=Invoice.Kind.TRIAL).first()
    if found is not None:
        return found
    with transaction.atomic(using="default"):
        invoice = Invoice.objects.create(
            number=_number(),
            school=school,
            kind=Invoice.Kind.TRIAL,
            plan=subscription.plan,
            period_label="Trial",
            period_starts_on=subscription.starts_on,
            period_ends_on=subscription.trial_ends_on,
            issued_on=subscription.starts_on,
            due_on=subscription.trial_ends_on,
            grace_ends_on=subscription.trial_ends_on,
            billed_to=common.billed_to(school),
        )
        common.event(invoice, "issued", "Free trial started")
    return invoice


def replace(
    invoice: Invoice,
    subscription: Subscription,
    *,
    plan: Plan,
    students: int,
    by=None,
    by_label: str = "",
    send: bool = True,
) -> Invoice:
    """Re-issue a period invoice on another plan or student count. What was paid on the old
    one becomes a credit on the new one ("Credit for unused Term plan")."""
    if invoice.kind != Invoice.Kind.PERIOD or invoice.state != Invoice.State.OPEN:
        raise ApiError("Only an open subscription invoice can be changed.", code="invalid")
    period = period_for(subscription, plan, after=invoice.period_starts_on - timedelta(days=1))
    paid = rules.money(invoice.amount_paid)
    with transaction.atomic(using="default"):
        locked = Invoice.objects.select_for_update().get(pk=invoice.pk)
        if locked.state != Invoice.State.OPEN:
            raise Conflict(
                "That invoice has just changed. Reload and try again.", code="invoice_changed"
            )
        locked.state = Invoice.State.VOID
        locked.voided_at = timezone.now()
        locked.void_reason = f"Replaced: {plan.label}, {students:,} students"
        locked.save(update_fields=["state", "voided_at", "void_reason", "updated_at"])
        # One-off add-ons billed on the old invoice move to the new one.
        SubscriptionAddOn.objects.filter(billed_on=locked).update(billed_on=None)
        new = issue_period(
            subscription,
            period,
            plan=plan,
            students=students,
            by=by,
            send=send,
            credit=paid,
            credit_label=f"Credit for unused {locked.plan.label if locked.plan else 'plan'}",
        )
        # Same period, same deadline: re-issuing mustn't buy a new grace period (a read-only
        # school switching plan would otherwise get full access back without paying).
        new.due_on = min(new.due_on, locked.due_on)
        new.grace_ends_on = min(new.grace_ends_on, locked.grace_ends_on)
        new.grace_action_on = locked.grace_action_on
        new.reminders_sent = list(locked.reminders_sent or [])
        new.save(
            update_fields=[
                "due_on",
                "grace_ends_on",
                "grace_action_on",
                "reminders_sent",
                "updated_at",
            ]
        )
        locked.replaced_by = new
        locked.save(update_fields=["replaced_by", "updated_at"])
        who = by.full_name if by else by_label
        common.event(
            locked, "replaced", f"Replaced by {new.number}" + (f" · {who}" if who else ""), by=by
        )
    return new


def custom_invoice(
    school,
    *,
    items: list[tuple[str, int, Decimal]],
    due: date,
    by,
    send: bool = True,
    note_period: str = "",
) -> Invoice:
    bill = rules.custom_bill(items, tax_lines=taxes())
    if bill.total <= 0:
        raise ApiError("Add at least one line with an amount.", code="invalid")
    today = timezone.localdate()
    if due < today:
        raise ApiError(
            "The due date can't be in the past.",
            code="invalid",
            extra={"due_on": ["The due date can't be in the past."]},
        )
    with transaction.atomic(using="default"):
        subscription = getattr(school, "subscription", None)
        grace = subscription.plan.grace_days if subscription else 14
        invoice = _save(
            Invoice(
                number=_number(),
                school=school,
                kind=Invoice.Kind.CUSTOM,
                plan=subscription.plan if subscription else None,
                period_label=note_period or "Other charges",
                issued_on=today,
                due_on=due,
                grace_ends_on=rules.grace_ends_on(due, grace),
                billed_to=common.billed_to(school),
                created_by=by,
            ),
            bill,
        )
        common.event(
            invoice, "issued", "Invoice issued and emailed" if send else "Invoice issued", by=by
        )
        if send:
            common.after_commit(lambda: _send(invoice.pk, "issued"))
    return invoice


def void(invoice: Invoice, *, reason: str, by, request=None) -> Invoice:
    if invoice.state == Invoice.State.VOID:
        raise Conflict("That invoice is already void.", code="already_void")
    if invoice.amount_paid > 0:
        raise ApiError(
            "This invoice has payments. Reverse them first, then void it.",
            code="has_payments",
        )
    with transaction.atomic(using="default"):
        locked = Invoice.objects.select_for_update().get(pk=invoice.pk)
        locked.state = Invoice.State.VOID
        locked.voided_at = timezone.now()
        locked.void_reason = reason.strip()[:300]
        locked.save(update_fields=["state", "voided_at", "void_reason", "updated_at"])
        SubscriptionAddOn.objects.filter(billed_on=locked).update(billed_on=None)
        common.event(locked, "voided", f"Voided · {locked.void_reason}", by=by)
        common.audit(
            "billing.invoice_voided",
            target=locked,
            actor=by,
            summary=f"{locked.number} · {locked.school.name} · {locked.void_reason}",
            request=request,
        )
    from .access import release_if_settled

    release_if_settled(locked.school, by=by)
    return locked


def remind(invoice: Invoice, *, by=None, days_before: int | None = None, today=None) -> Invoice:
    """SMS and email to the billing contact. By hand at most once a day."""
    today = today or timezone.localdate()
    if invoice.state != Invoice.State.OPEN or invoice.balance <= 0:
        raise ApiError("That invoice has nothing to pay.", code="nothing_due")
    with transaction.atomic(using="default"):
        locked = Invoice.objects.select_for_update().get(pk=invoice.pk)
        if days_before is None and locked.last_reminded_on == today:
            raise Conflict("A reminder already went out today.", code="already_reminded")
        sent = list(locked.reminders_sent or [])
        if days_before is not None:
            # This one and any earlier ones the job missed.
            sent = sorted(
                {*sent, *(d for d in rules.REMINDER_DAYS if d >= days_before)}, reverse=True
            )
        count = locked.events.filter(kind="reminder").count() + 1
        locked.reminders_sent = sent
        locked.last_reminded_on = today
        locked.save(update_fields=["reminders_sent", "last_reminded_on", "updated_at"])
        common.event(locked, "reminder", f"Reminder {count} (SMS & email)", by=by)
        days = max((locked.due_on - today).days, 0)
        stamp = f"{today.isoformat()}:{count}"
        common.after_commit(lambda: _send(locked.pk, "reminder", days=days, stamp=stamp))
    return locked


def unpaid():
    """Open invoices (not trials) with something left to pay."""
    return (
        Invoice.objects.filter(state=Invoice.State.OPEN)
        .exclude(kind=Invoice.Kind.TRIAL)
        .filter(amount_paid__lt=F("total"))
    )


def _send(invoice_pk: int, kind: str, *, days: int | None = None, stamp: str = "") -> None:
    from ..tasks import send_invoice_message

    send_invoice_message.delay(invoice_pk, kind, days=days, stamp=stamp)

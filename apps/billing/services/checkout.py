"""A school renews or changes plan (09/08) and pays: Mobile Money or card through
Paystack's checkout, or "Bank transfer (invoice)" which just sends the invoice.

What the school pays for (the "target"):
- the oldest unpaid subscription invoice, if any (a read-only school renewing, 09/09);
- otherwise the next period, invoiced now if it isn't yet ("Pay next term early").
Choosing another plan replaces that invoice; anything already paid on it is credited.
"""

import logging
import secrets
from dataclasses import dataclass
from datetime import date, timedelta

from django.db import transaction
from django.utils import timezone

from apps.core.errors import ApiError, Conflict, NotFoundError
from apps.tenancy.models import Plan, Subscription

from .. import paystack, rules, school_data
from ..models import BillingPolicy, BillingProfile, Checkout, Invoice, Payment
from . import common, invoicing, payments

logger = logging.getLogger(__name__)

STALE_AFTER = timedelta(hours=48)  # an unpaid checkout is abandoned after this
CHECK_AFTER = timedelta(minutes=10)  # the reconcile job leaves fresh ones to the browser


@dataclass
class Target:
    invoice: Invoice | None
    period: rules.Period  # on the subscription's renewal plan
    current: bool  # the period has already started (paying late)


def subscription_for(school) -> Subscription:
    found = (
        Subscription.objects.select_related("plan", "next_plan", "school")
        .filter(school_id=school.pk)
        .first()
    )
    if found is None:
        raise NotFoundError("This school has no subscription.")
    return found


def target(subscription: Subscription, today: date) -> Target:
    owed = (
        invoicing.unpaid()
        .filter(school=subscription.school, kind=Invoice.Kind.PERIOD)
        .order_by("period_starts_on")
        .first()
    )
    if owed is not None:
        period = rules.Period(
            owed.period_starts_on,
            owed.period_ends_on,
            owed.period_label,
            owed.period_terms,
            owed.period_estimated,
        )
        return Target(owed, period, owed.period_starts_on <= today)
    period = invoicing.next_period(subscription, today=today)
    return Target(
        invoicing.open_period_invoice(subscription.school, period.starts_on),
        period,
        period.starts_on <= today,
    )


def _plan(code: str, subscription: Subscription) -> Plan:
    plan = Plan.objects.filter(code=code).first()
    if plan is None or (not plan.is_active and plan.pk != subscription.plan_id):
        raise ApiError(
            "Choose one of the plans on offer.",
            code="invalid",
            extra={"plan": ["Choose one of the plans on offer."]},
        )
    return plan


def _term_price():
    plan = Plan.objects.filter(per="term", is_active=True).order_by("price_per_student").first()
    return plan.price_per_student if plan else None


def quote(
    school, *, plan_code: str, students: int | None = None, today: date | None = None
) -> dict:
    """The order summary (09/08), without saving anything."""
    today = today or timezone.localdate()
    subscription = subscription_for(school)
    plan = _plan(plan_code, subscription)
    goal = target(subscription, today)
    counted = school_data.active_students(school)
    existing = goal.invoice
    if students is None:
        students = existing.students if existing and existing.plan_id == plan.pk else counted
    problem = rules.students_problem(students, counted)
    if problem:
        raise ApiError(problem, code="invalid", extra={"students": [problem]})

    starts = existing.period_starts_on if existing is not None else goal.period.starts_on
    keep = existing is not None and existing.plan_id == plan.pk and existing.students == students
    if keep:
        period = rules.Period(
            existing.period_starts_on,
            existing.period_ends_on,
            existing.period_label,
            existing.period_terms,
            existing.period_estimated,
        )
        lines = [_line(line) for line in existing.lines.all()]
        subtotal, tax, credit, total = (
            existing.subtotal,
            existing.tax,
            existing.credit,
            existing.total,
        )
        paid = existing.amount_paid
    else:
        period = invoicing.period_for(subscription, plan, after=starts - timedelta(days=1))
        paid_before = existing.amount_paid if existing else rules.ZERO
        bill, _ = invoicing.plan_bill(
            subscription,
            plan,
            period,
            students=students,
            counted_on=today,
            credit=paid_before,
            credit_label=f"Credit for unused {existing.plan.label}"
            if existing and existing.plan
            else "",
        )
        lines = [line.as_dict() for line in bill.lines]
        subtotal, tax, credit, total = bill.subtotal, bill.tax, bill.credit, bill.total
        paid = rules.ZERO
    balance = max(rules.money(total) - rules.money(paid), rules.ZERO)
    return {
        "plan": {
            "code": plan.code,
            "label": plan.label,
            "per": plan.per,
            "price_per_student": plan.price_per_student,
            "unit": rules.unit(plan.per),
        },
        "period": period.as_dict(),
        "students": students,
        "students_counted": counted,
        "lines": lines,
        "subtotal": subtotal,
        "tax": tax,
        "tax_note": ""
        if invoicing.taxes()
        else "VAT & levies (if applicable): none on this invoice",
        "credit": credit,
        "total": total,
        "paid": paid,
        "balance": balance,
        "paying_late": goal.current,
        "invoice": existing.number if existing else None,
        "note": _note(subscription, plan, goal, students),
    }


def _line(line) -> dict:
    return {
        "kind": line.kind,
        "description": line.description,
        "quantity": line.quantity,
        "unit_price": line.unit_price,
        "amount": line.amount,
    }


def _note(subscription: Subscription, plan: Plan, goal: Target, students: int) -> str:
    parts = []
    if plan.pk != subscription.plan_id and not goal.current and subscription.renews_on:
        current = (subscription.plan.label or "").replace(" plan", "").lower()
        ends = rules.day_month_year(subscription.renews_on)
        label = _current_label(subscription)
        parts.append(
            f"Switching to {plan.label.replace(' plan', '').lower()} takes effect when "
            f"{label or f'your {current} plan'} ends on {ends}."
        )
    if plan.per == "year":
        term_price = _term_price()
        if term_price is not None:
            saving = rules.yearly_saving(term_price, plan.price_per_student, students)
            if saving > 0:
                parts.append(
                    f"You save {rules.cedis_short(saving)} compared with three term invoices."
                )
    return " ".join(parts)


def _current_label(subscription: Subscription) -> str:
    invoice = (
        Invoice.objects.filter(
            school_id=subscription.school_id,
            kind=Invoice.Kind.PERIOD,
            period_starts_on=subscription.period_starts_on,
        )
        .exclude(state=Invoice.State.VOID)
        .first()
    )
    return invoice.period_label.split(" · ")[0] if invoice else ""


def prepare_invoice(
    school, *, plan_code: str, students: int, by_label: str, send: bool, today: date | None = None
) -> Invoice:
    """The invoice the school is about to pay: kept, issued now, or replaced."""
    today = today or timezone.localdate()
    subscription = subscription_for(school)
    plan = _plan(plan_code, subscription)
    counted = school_data.active_students(school)
    problem = rules.students_problem(students, counted)
    if problem:
        raise ApiError(problem, code="invalid", extra={"students": [problem]})
    goal = target(subscription, today)
    existing = goal.invoice
    keep = existing is not None and existing.plan_id == plan.pk and existing.students == students
    if keep and existing.balance <= 0:
        raise Conflict("That invoice is already paid.", code="already_paid")
    if keep:
        invoice = existing
    elif existing is not None:
        invoice = invoicing.replace(
            existing, subscription, plan=plan, students=students, by_label=by_label, send=send
        )
    else:
        period = invoicing.period_for(
            subscription, plan, after=goal.period.starts_on - timedelta(days=1)
        )
        invoice = invoicing.issue_period(
            subscription, period, plan=plan, students=students, today=today, send=send
        )
    with transaction.atomic(using="default"):
        locked = Subscription.objects.select_for_update().get(pk=subscription.pk)
        under_way = locked.period_starts_on == invoice.period_starts_on or (
            locked.renews_on is None and invoice.period_starts_on <= today
        )
        if under_way:
            # Paying for the period under way (late, or a new school): it changes now.
            locked.plan_id = invoice.plan_id
            locked.period_starts_on = invoice.period_starts_on
            locked.renews_on = invoice.period_ends_on
            locked.students_billed = invoice.students
            locked.next_plan = None
        else:
            # The next period: "Switch at renewal".
            locked.next_plan_id = None if plan.pk == locked.plan_id else plan.pk
        locked.save()
    return invoice


def switch_at_renewal(
    subscription: Subscription, plan: Plan | None, *, by=None, by_label: str = ""
) -> Subscription:
    """ "Switch at renewal" (09/07), or cancel it with plan=None. An invoice already issued
    for the next period is re-issued on the chosen plan (anything paid is credited)."""
    subscription.next_plan = None if plan is None or plan.pk == subscription.plan_id else plan
    subscription.save(update_fields=["next_plan", "updated_at"])
    if subscription.renews_on:
        upcoming = invoicing.open_period_invoice(
            subscription.school, subscription.renews_on + timedelta(days=1)
        )
        wanted = subscription.renewal_plan
        if upcoming is not None and upcoming.plan_id != wanted.pk:
            invoicing.replace(
                upcoming,
                subscription,
                plan=wanted,
                students=upcoming.students,
                by=by,
                by_label=by_label,
            )
    return subscription


def start(
    school,
    *,
    plan_code: str,
    students: int,
    method: str,
    network: str = "",
    phone: str = "",
    account=None,
    today: date | None = None,
) -> dict:
    if method not in rules.CHECKOUT_METHODS:
        raise ApiError("Choose how to pay.", code="invalid", extra={"method": ["Choose."]})
    if method == "momo" and network and network not in rules.NETWORKS:
        raise ApiError("Choose the network.", code="invalid", extra={"network": ["Choose."]})
    gateway = paystack.gateway() if method != "bank" else None
    if method != "bank" and gateway is None:
        raise ApiError(
            "Online payment isn't available right now. Choose bank transfer, or try later.",
            code="online_payments_unavailable",
            status=503,
        )
    who = account.user.full_name if account else ""
    invoice = prepare_invoice(
        school,
        plan_code=plan_code,
        students=students,
        by_label=who,
        send=method == "bank",
        today=today,
    )
    _remember_method(school, method, network, phone)
    if invoice.balance <= 0:  # a credit from the replaced invoice covers it
        return {
            "method": method,
            "invoice": invoice.number,
            "amount": rules.ZERO,
            "message": "Nothing more to pay: your earlier payment covers it.",
        }
    if method == "bank":
        common.audit(
            "billing.invoice_requested",
            target=invoice,
            actor_label=who,
            summary=f"{school.name} chose bank transfer · {invoice.number} · "
            f"{rules.cedis(invoice.balance)}",
        )
        return {
            "method": "bank",
            "invoice": invoice.number,
            "amount": invoice.balance,
            "bank_details": BillingPolicy.current().bank_details,
            "message": f"Invoice {invoice.number} is on its way to "
            f"{common.contact(school)['email']}.",
        }

    reference = f"{invoice.number}-{secrets.token_hex(4)}"
    email = common.contact(school)["email"] or (account.user.email if account else "")
    link = common.school_link(school, f"/settings/subscription?checkout={reference}")
    try:
        started = gateway.initialize(
            email=email,
            amount=rules.pesewas(invoice.balance),
            reference=reference,
            callback_url=link,
            channels=paystack.CHANNELS[method],
            metadata={
                "invoice": invoice.number,
                "school": school.slug,
                "school_id": str(school.public_id),
            },
        )
    except paystack.GatewayError as error:
        logger.warning("Paystack initialize failed for %s: %s", invoice.number, error)
        raise ApiError(
            "We couldn't reach the payment provider. Please try again.",
            code="payment_provider_error",
            status=502,
        ) from error
    checkout = Checkout.objects.create(
        reference=started.reference or reference,
        invoice=invoice,
        school_id=school.pk,
        amount=invoice.balance,
        method=method,
        email=email,
        authorization_url=started.authorization_url,
        access_code=started.access_code,
        started_by_label=who,
    )
    return {
        "method": method,
        "invoice": invoice.number,
        "amount": checkout.amount,
        "checkout": {
            "reference": checkout.reference,
            "authorization_url": checkout.authorization_url,
            "access_code": checkout.access_code,
            "public_key": _public_key(),
        },
    }


def _public_key() -> str:
    from django.conf import settings

    return settings.PAYSTACK_PUBLIC_KEY


def _remember_method(school, method: str, network: str, phone: str) -> None:
    details, _ = BillingProfile.objects.get_or_create(school_id=school.pk)
    details.method = method
    if method == "momo":
        details.momo_network = network or details.momo_network
        details.momo_number = phone or details.momo_number
    details.save()


def _live(invoice: Invoice) -> Invoice:
    """A checkout's invoice may have been replaced since: pay the one that replaced it."""
    seen = 0
    while invoice.state == Invoice.State.VOID and invoice.replaced_by_id and seen < 5:
        invoice = invoice.replaced_by
        seen += 1
    return invoice


def confirm(reference: str, *, school=None) -> Checkout:
    """Ask Paystack how a checkout went; record the payment once if it succeeded."""
    query = Checkout.objects.select_related("invoice", "school")
    if school is not None:
        query = query.filter(school_id=school.pk)
    checkout = query.filter(reference=reference).first()
    if checkout is None:
        raise NotFoundError("We couldn't find that payment.")
    if checkout.status == Checkout.Status.PAID:
        return checkout
    gateway = paystack.gateway()
    if gateway is None:
        raise ApiError(
            "Online payment isn't available right now.",
            code="online_payments_unavailable",
            status=503,
        )
    try:
        result = gateway.verify(checkout.reference)
    except paystack.GatewayError as error:
        if error.retryable:
            raise ApiError(
                "We couldn't reach the payment provider. Please try again.",
                code="payment_provider_error",
                status=502,
            ) from error
        result = paystack.Verification(
            reference=checkout.reference, status="failed", gateway_response=str(error)
        )

    now = timezone.now()
    if result.status == "success" and result.currency == "GHS" and result.amount > 0:
        return _paid(checkout, result)
    with transaction.atomic(using="default"):
        locked = Checkout.objects.select_for_update().get(pk=checkout.pk)
        if locked.status != Checkout.Status.PENDING:
            return locked
        locked.checked_at = now
        locked.gateway_response = (result.gateway_response or result.status)[:200]
        if result.status == "success":  # wrong currency or no amount: never counted
            logger.error(
                "Paystack %s: success with %s %s", locked.reference, result.amount, result.currency
            )
            locked.status = Checkout.Status.FAILED
        elif result.status in {"failed", "reversed"}:
            locked.status = Checkout.Status.FAILED
        elif now - locked.created_at > STALE_AFTER:
            locked.status = Checkout.Status.ABANDONED
        locked.save()
    return locked


def _paid(checkout: Checkout, result: paystack.Verification) -> Checkout:
    with transaction.atomic(using="default"):
        locked = Checkout.objects.select_for_update().select_related("invoice").get(pk=checkout.pk)
        if locked.status == Checkout.Status.PAID:
            return locked
        invoice = _live(locked.invoice)
        received = timezone.localdate(result.paid_at) if result.paid_at else timezone.localdate()
        try:
            payment = payments.record(
                invoice,
                amount=rules.from_pesewas(result.amount),
                received_on=min(received, timezone.localdate()),
                method="momo" if result.channel == "mobile_money" else "card",
                reference=locked.reference,
                note="Paid online through Paystack",
                by_label=locked.started_by_label or locked.school.name,
                source=Payment.Source.PAYSTACK,
                provider_fee=rules.from_pesewas(result.fees) if result.fees is not None else None,
            )
        except Conflict:
            # Recorded a moment ago (the webhook and the browser both asked).
            payment = Payment.objects.filter(
                reference=locked.reference, state=Payment.State.RECORDED
            ).first()
        except ApiError:
            # Money was taken but the invoice can't take it (voided by staff): staff must
            # sort it out by hand. The checkout stays pending so it's visible.
            logger.exception("Paystack payment %s couldn't be recorded", locked.reference)
            locked.gateway_response = "Paid, but the invoice is void: record it by hand"
            locked.checked_at = timezone.now()
            locked.save(update_fields=["gateway_response", "checked_at", "updated_at"])
            return locked
        locked.status = Checkout.Status.PAID
        locked.payment = payment
        locked.checked_at = timezone.now()
        locked.gateway_response = result.gateway_response[:200]
        locked.save()
    return locked


def handle_webhook(body: bytes, signature: str) -> int:
    """The HTTP status to answer Paystack with: 200 when done (or nothing to do), 400 for
    a bad signature, 503 to have Paystack try again later."""
    import json

    if not paystack.signature_ok(paystack.webhook_secret(), body, signature):
        return 400
    try:
        payload = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return 400
    if payload.get("event") != "charge.success":
        return 200
    reference = str((payload.get("data") or {}).get("reference") or "")
    if reference and not Checkout.objects.filter(reference=reference).exists():
        return _fee_payment(reference)
    if not reference:
        return 200
    try:
        confirm(reference)
    except ApiError as error:
        logger.warning("Paystack webhook for %s: %s", reference, error)
        return 503
    return 200


def _fee_payment(reference: str) -> int:
    """A parent's fee payment (KF-<school>-…): checked in that school's database."""
    from apps.fees.services import online
    from apps.tenancy.models import School

    if online.school_pk(reference) is None:
        return 200  # not one of ours
    try:
        online.confirm_from_webhook(reference)
    except School.DoesNotExist:
        return 200
    except ApiError as error:
        logger.warning("Paystack webhook for fee payment %s: %s", reference, error)
        return 503
    except Exception:
        logger.exception("Paystack webhook for fee payment %s failed", reference)
        return 503
    return 200


def reconcile(now=None) -> int:
    """Every 15 minutes: check checkouts nobody came back from."""
    now = now or timezone.now()
    paid = 0
    pending = Checkout.objects.filter(
        status=Checkout.Status.PENDING, created_at__lte=now - CHECK_AFTER
    ).order_by("created_at")
    for checkout in pending[:200]:
        try:
            if confirm(checkout.reference).status == Checkout.Status.PAID:
                paid += 1
        except Exception:
            logger.warning("Couldn't check Paystack payment %s", checkout.reference, exc_info=True)
    return paid

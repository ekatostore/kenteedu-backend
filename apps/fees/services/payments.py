"""Recording payments (screen 08/02). A payment gets a receipt number, updates its invoice,
and the guardian gets a receipt by SMS/email. Mistakes are reversed, never deleted."""

from datetime import date
from decimal import Decimal

from django.db import IntegrityError
from django.utils import timezone

from apps.audit.services import record_event
from apps.core.errors import ApiError, Conflict
from apps.notifications.events import PAYMENT_RECEIVED_SCHOOL
from apps.tenancy.context import atomic

from .. import rules
from ..models import Invoice, InvoiceLine, Payment
from . import common, discounts, invoices

NEEDS_REFERENCE = {"momo", "bank", "cheque", "card"}


def _field(name: str, message: str) -> ApiError:
    return ApiError(message, code="invalid", extra={name: [message]})


def _early(invoice: Invoice, amount: Decimal, paid_on: date) -> tuple[Decimal, object]:
    """The early-payment discount, if this payment clears the rest in time."""
    if invoice.lines.filter(kind="discount", discount__rule="early_payment").exists():
        return rules.ZERO, None
    discount = discounts.early_payment(invoice.term)
    if discount is None or discount.kind != "percent":
        return rules.ZERO, None
    off = rules.early_discount(
        invoice.balance, rate=discount.value, until=discount.early_until, paid_on=paid_on
    )
    if off > rules.ZERO and rules.money(amount) == invoice.balance - off:
        return off, discount
    return rules.ZERO, None


def record(school, invoice: Invoice, data: dict, *, account, request=None) -> Payment:
    """account: who recorded it, or None for a parent's online payment (data["online"])."""
    amount = rules.money(data["amount"])
    method = data["method"]
    online = bool(data.get("online"))
    paid_on = data.get("paid_on") or timezone.localdate()
    reference = (data.get("reference") or "").strip()
    if invoice.state != Invoice.State.ISSUED:
        raise Conflict("This invoice isn’t open for payments.", code="not_issued")
    if paid_on > timezone.localdate():
        raise _field("paid_on", "The payment date can’t be in the future.")
    if method == "momo" and not data.get("network") and not online:  # Paystack may not say
        raise _field("network", "Choose the Mobile Money network.")
    if method in NEEDS_REFERENCE and not reference:
        raise _field("reference", "Enter the transaction ID or reference.")
    if (
        reference
        and Payment.objects.filter(
            method=method, reference__iexact=reference, state=Payment.State.RECORDED
        ).exists()
    ):
        raise Conflict(
            f"A payment with reference {reference} is already recorded.", code="duplicate_reference"
        )
    off, early = _early(invoice, amount, paid_on)
    allow_part = invoice.structure.allow_part_payments if invoice.structure else True
    problem = rules.payment_problem(amount, balance=invoice.balance - off, allow_part=allow_part)
    if problem:
        raise _field("amount", problem)
    try:
        with atomic():
            locked = Invoice.objects.select_for_update().get(pk=invoice.pk)
            if early is not None:
                InvoiceLine.objects.create(
                    invoice=locked,
                    description=early.name,
                    amount=-off,
                    kind="discount",
                    discount=early,
                )
            payment = Payment.objects.create(
                receipt_number=common.receipt_number(),
                invoice=locked,
                student=locked.student,
                amount=amount,
                paid_on=paid_on,
                method=method,
                network=data.get("network", "") if method == "momo" else "",
                reference=reference,
                payer_phone=data.get("payer_phone", ""),
                note=data.get("note", ""),
                received_by=account.user if account else None,
                online=online,
            )
            invoices.recompute(locked)
            record_event(
                "fees.payment_online" if online else "fees.payment_recorded",
                actor=account.user if account else None,
                actor_label="Paystack" if account is None else "",
                target=payment,
                summary=f"{payment.receipt_number} · {rules.cedis(amount)} · {locked.number}",
                request=request,
            )
    except IntegrityError as error:
        raise Conflict(
            f"A payment with reference {reference} is already recorded.", code="duplicate_reference"
        ) from error
    if data.get("send_receipt", True):
        send_receipt(school, payment)  # its messages go out once the payment is saved
    _tell_staff(school, payment, account)
    return payment


def receipt_values(payment: Payment) -> dict:
    invoice = payment.invoice
    return {
        **invoices.values(invoice),
        "amount": rules.ghs(payment.amount),
        "receipt_number": payment.receipt_number,
        "date": f"{payment.paid_on.day} {payment.paid_on:%b %Y}",
    }


def send_receipt(school, payment: Payment):
    from apps.communication.services.outbox import tell_guardian

    payment.invoice.refresh_from_db()
    return tell_guardian(
        school,
        payment.student,
        "payment_received",
        receipt_values(payment),
        key=f"fees.receipt:{payment.pk}",
        event=PAYMENT_RECEIVED_SCHOOL,
        link=f"/parent/fees/{payment.invoice.public_id}",
    )


def _tell_staff(school, payment: Payment, account) -> None:
    """The bursar's in-app feed (each person's preferences decide the channels)."""
    from apps.communication.services import notify as notifier

    staff = [
        a
        for a in notifier.staff_with("fees", "view", whole_school=True)
        if account is None or a.pk != account.pk
    ]
    if staff:
        notifier.notify(
            school,
            PAYMENT_RECEIVED_SCHOOL,
            accounts=staff,
            title=f"{rules.cedis(payment.amount)} from {payment.student.short_name}",
            body=f"{payment.receipt_number} · {rules.METHODS[payment.method]}"
            + (" · paid online" if payment.online else ""),
            link=f"/fees/invoices/{payment.invoice.public_id}",
            dedupe=f"staff:{payment.pk}",
        )


def reverse(payment: Payment, *, reason: str, by=None, request=None) -> Payment:
    if payment.state != Payment.State.RECORDED:
        raise Conflict("This payment has already been reversed.", code="already_reversed")
    if not reason.strip():
        raise _field("reason", "Say why the payment is reversed.")
    with atomic():
        payment.state = Payment.State.REVERSED
        payment.reversed_at = timezone.now()
        payment.reversed_by = by
        payment.reverse_reason = reason.strip()
        payment.save(
            update_fields=["state", "reversed_at", "reversed_by", "reverse_reason", "updated_at"]
        )
        # An early-payment discount only stands if the invoice is still settled early.
        payment.invoice.lines.filter(kind="discount", discount__rule="early_payment").delete()
        invoices.recompute(payment.invoice)
        record_event(
            "fees.payment_reversed",
            actor=by,
            target=payment,
            summary=f"{payment.receipt_number}: {reason.strip()}",
            request=request,
        )
    return payment


def search(queryset, params):
    if params.get("method"):
        queryset = queryset.filter(method=params["method"])
    if params.get("from"):
        queryset = queryset.filter(paid_on__gte=params["from"])
    if params.get("to"):
        queryset = queryset.filter(paid_on__lte=params["to"])
    if params.get("state"):
        queryset = queryset.filter(state=params["state"])
    if params.get("q"):
        from django.db.models import Q

        q = params["q"].strip()
        queryset = queryset.filter(
            Q(receipt_number__icontains=q)
            | Q(reference__icontains=q)
            | Q(student__first_name__icontains=q)
            | Q(student__last_name__icontains=q)
            | Q(invoice__number__icontains=q)
        )
    return queryset

"""Payments against platform invoices: recorded by KenteEdu staff (02/14) or confirmed from
Paystack. Reversed, never deleted; a reference is recorded only once."""

import re
from datetime import date

from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from apps.core.errors import ApiError, Conflict
from apps.core.models import next_reference

from .. import rules
from ..models import Invoice, Payment
from . import common

RECEIPT_PREFIX = "KR"
MAX_PROOF = 5 * 1024 * 1024
PROOF_TYPES = {
    "application/pdf": b"%PDF-",
    "image/png": b"\x89PNG\r\n\x1a\n",
    "image/jpeg": b"\xff\xd8\xff",
}
NEEDS_REFERENCE = {"momo", "bank", "card", "cheque"}


def read_proof(upload) -> tuple[str, str, bytes]:
    """A bank slip or screenshot: PDF, PNG or JPEG up to 5 MB, checked from its first bytes."""
    if upload.size > MAX_PROOF:
        raise ApiError(
            "Proof of payment can be up to 5 MB.",
            code="file_too_big",
            extra={"proof": ["Proof of payment can be up to 5 MB."]},
        )
    data = upload.read()
    kind = next((t for t, magic in PROOF_TYPES.items() if data.startswith(magic)), None)
    if kind is None:
        raise ApiError(
            "Attach a PDF, PNG or JPEG.",
            code="invalid_file",
            extra={"proof": ["Attach a PDF, PNG or JPEG."]},
        )
    name = re.sub(r"[^\w .()-]", "_", upload.name or "proof").strip()[-200:] or "proof"
    return name, kind, data


def record(
    invoice: Invoice,
    *,
    amount,
    received_on: date,
    method: str,
    reference: str = "",
    network: str = "",
    note: str = "",
    proof=None,
    by=None,
    by_label: str = "",
    source: str = Payment.Source.CONSOLE,
    provider_fee=None,
    restore_access: bool = False,
    email_receipt: bool = True,
    request=None,
    today: date | None = None,
) -> Payment:
    today = today or timezone.localdate()
    amount = rules.money(amount)
    reference = (reference or "").strip()
    if invoice.state != Invoice.State.OPEN:
        raise ApiError("That invoice is void.", code="invoice_void")
    if amount <= 0:
        raise ApiError(
            "Enter an amount above zero.",
            code="invalid",
            extra={"amount": ["Enter an amount above zero."]},
        )
    if received_on > today:
        raise ApiError(
            "The date can't be in the future.",
            code="invalid",
            extra={"received_on": ["The date can't be in the future."]},
        )
    if method not in rules.METHODS:
        raise ApiError("Choose how it was paid.", code="invalid", extra={"method": ["Choose."]})
    if method in NEEDS_REFERENCE and not reference:
        raise ApiError(
            "Enter the payment reference.",
            code="invalid",
            extra={"reference": ["Enter the payment reference."]},
        )
    proof_name, proof_type, proof_data = read_proof(proof) if proof else ("", "", None)

    try:
        with transaction.atomic(using="default"):
            locked = Invoice.objects.select_for_update().get(pk=invoice.pk)
            if locked.state != Invoice.State.OPEN:
                raise ApiError("That invoice is void.", code="invoice_void")
            balance = locked.balance
            # Staff can't take more than is owed; Paystack has already taken the money.
            if source == Payment.Source.CONSOLE and amount > balance:
                raise ApiError(
                    f"That's more than the balance of {rules.cedis(balance)}.",
                    code="more_than_balance",
                    extra={"amount": [f"The balance is {rules.cedis(balance)}."]},
                )
            if (
                reference
                and Payment.objects.filter(
                    method=method, reference__iexact=reference, state=Payment.State.RECORDED
                ).exists()
            ):
                raise Conflict(
                    "That reference has already been recorded.",
                    code="reference_used",
                    extra={"reference": ["Already recorded."]},
                )
            payment = Payment.objects.create(
                receipt_number=next_reference(RECEIPT_PREFIX, using="default"),
                invoice=locked,
                school_id=locked.school_id,
                amount=amount,
                received_on=received_on,
                method=method,
                network=network if method == "momo" else "",
                reference=reference,
                note=note.strip()[:300],
                source=source,
                provider_fee=provider_fee,
                proof_name=proof_name,
                proof_type=proof_type,
                proof=proof_data,
                recorded_by=by,
                recorded_by_label=by_label,
            )
            Invoice.objects.filter(pk=locked.pk).update(amount_paid=F("amount_paid") + amount)
            locked.refresh_from_db()
            how = rules.METHODS[method] + (f" · {reference}" if reference else "")
            text = f"Payment of {rules.cedis(amount)} received ({how})"
            if locked.amount_paid > locked.total:
                text += f" · overpaid by {rules.cedis(locked.amount_paid - locked.total)}"
            common.event(locked, "payment", text, by=by)
            common.audit(
                "billing.payment_recorded",
                target=locked,
                actor=by,
                actor_label="" if by else (by_label or "Paystack"),
                summary=f"Payment received · {rules.cedis(amount)} · {locked.school.name} · "
                f"{locked.number}",
                request=request,
            )
            payment_pk = payment.pk
            if email_receipt:
                common.after_commit(lambda: _receipt(payment_pk))
            if source == Payment.Source.PAYSTACK:
                common.after_commit(lambda: _notify_staff(payment_pk))
    except IntegrityError as error:  # two requests with one reference at the same moment
        raise Conflict(
            "That reference has already been recorded.", code="reference_used"
        ) from error

    from .access import release_if_settled

    release_if_settled(
        locked.school,
        by=by,
        by_label=by_label,
        force=restore_access,
        request=request,
        today=today,
    )
    return payment


def reverse(payment: Payment, *, reason: str, by, request=None) -> Payment:
    if payment.state == Payment.State.REVERSED:
        raise Conflict("That payment is already reversed.", code="already_reversed")
    if payment.invoice.replaced_by_id:
        raise ApiError(
            f"This payment was carried as a credit to {payment.invoice.replaced_by.number}. "
            "Void that invoice's credit by issuing a corrected invoice instead.",
            code="carried_forward",
        )
    with transaction.atomic(using="default"):
        locked = Payment.objects.select_for_update().get(pk=payment.pk)
        locked.state = Payment.State.REVERSED
        locked.reversed_at = timezone.now()
        locked.reversed_by = by
        locked.reverse_reason = reason.strip()[:300]
        locked.save()
        Invoice.objects.filter(pk=locked.invoice_id).update(
            amount_paid=F("amount_paid") - locked.amount
        )
        common.event(
            locked.invoice,
            "reversed",
            f"Payment {locked.receipt_number} of {rules.cedis(locked.amount)} reversed · "
            f"{locked.reverse_reason}",
            by=by,
        )
        common.audit(
            "billing.payment_reversed",
            target=locked.invoice,
            actor=by,
            summary=f"{locked.receipt_number} · {rules.cedis(locked.amount)} · "
            f"{locked.reverse_reason}",
            request=request,
        )
    return locked


def _receipt(payment_pk: int) -> None:
    from ..tasks import send_receipt

    send_receipt.delay(payment_pk)


def _notify_staff(payment_pk: int) -> None:
    from ..tasks import notify_payment

    notify_payment.delay(payment_pk)

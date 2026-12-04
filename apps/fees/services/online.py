"""Parents pay fees online: Mobile Money or card through Paystack's own checkout.

The money goes through KenteEdu's Paystack account, split to the school's own Paystack
subaccount, so it settles straight to the school's bank or Mobile Money account. The school
sets that account up in Settings → Integrations (a School Admin, with their password).
KenteEdu takes FEE_PAYMENTS_PLATFORM_PERCENT (0 by default); FEE_PAYMENTS_BEARER says who
pays Paystack's own fee ("subaccount": the school).

A payment counts only after Paystack's verify API confirms it, in GHS, as for platform
billing (apps.billing.services.checkout). The parent's return, the webhook and an hourly job
all trigger that check, and the payment is recorded once, with a receipt like any other.
Money that arrives for an invoice that can no longer take it (cancelled, or already paid at
the office) isn't lost: the checkout is marked "needs the fees office" and staff are told.

References look like KF-<school id>-<random>, so the platform's webhook knows the school.
"""

import logging
import secrets
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from apps.audit.services import record_event
from apps.billing import paystack
from apps.core.errors import ApiError, Conflict, NotFoundError
from apps.tenancy.context import atomic

from .. import rules
from ..models import Invoice, OnlineCheckout, OnlinePaymentSetup, Payment
from . import discounts

logger = logging.getLogger(__name__)

PREFIX = "KF"
STALE_AFTER = timedelta(hours=48)
CHECK_AFTER = timedelta(minutes=10)  # the hourly job leaves fresh ones to the browser
MINIMUM = Decimal("1.00")
KINDS = {"mobile_money": "Mobile Money", "ghipss": "Bank account"}
NETWORK_CODES = {  # Paystack's authorization.bank → our network
    "mtn": "mtn",
    "vod": "telecel",
    "vodafone": "telecel",
    "telecel": "telecel",
    "atl": "airteltigo",
    "tgo": "airteltigo",
    "airteltigo": "airteltigo",
    "airtel": "airteltigo",
}


def _field(name: str, message: str) -> ApiError:
    return ApiError(message, code="invalid", extra={name: [message]})


def setup() -> OnlinePaymentSetup:
    found, _ = OnlinePaymentSetup.objects.get_or_create(pk=1)
    return found


def _gateway():
    return paystack.gateway()


def _fees_on(school) -> bool:
    return "fees" in (getattr(school, "allowed_modules", None) or ())


def _masked(number: str) -> str:
    return f"•••• {number[-4:]}" if len(number) > 4 else number


# --- Settings → Integrations --------------------------------------------------------------------


def status(school) -> dict:
    """The Mobile Money & cards card."""
    found = setup()
    attention = OnlineCheckout.objects.select_related("invoice", "invoice__student").filter(
        status=OnlineCheckout.Status.ATTENTION
    )
    return {
        "provider": "Paystack",
        "available": _gateway() is not None,
        "fees_module": _fees_on(school),
        "enabled": found.enabled and bool(found.subaccount_code),
        "settlement": status_of(found),
        "school_pays_fee": settings.FEE_PAYMENTS_BEARER == "subaccount",
        "platform_percent": settings.FEE_PAYMENTS_PLATFORM_PERCENT,
        "attention": [
            {
                "reference": c.reference,
                "amount": rules.money(c.paid_amount or c.amount),
                "invoice": {"id": str(c.invoice.public_id), "number": c.invoice.number},
                "student": c.invoice.student.short_name,
                "problem": c.problem,
                "created_at": c.created_at,
            }
            for c in attention[:10]
        ],
        "attention_count": attention.count(),
        "note": "Parents pay by Mobile Money or card. The money settles to the school’s own "
        "account; Paystack takes its fee from each payment.",
    }


def status_of(found: OnlinePaymentSetup) -> dict | None:
    if not found.subaccount_code:
        return None
    return {
        "kind": found.kind,
        "kind_label": KINDS.get(found.kind, ""),
        "bank_code": found.bank_code,
        "bank_name": found.bank_name,
        "account_number": _masked(found.account_number),
        "account_name": found.account_name,
        "business_name": found.business_name,
        "changed_at": found.updated_at,
    }


def banks(kind: str) -> list[dict]:
    if kind not in KINDS:
        raise _field("type", "Choose Mobile Money or a bank.")
    gateway = _gateway()
    if gateway is None:
        raise ApiError(
            "Online payment isn’t set up on the server yet.",
            code="online_payments_unavailable",
            status=503,
        )
    key = f"fees:paystack-banks:{kind}"
    cached = cache.get(key)
    if cached is None:
        try:
            cached = [{"code": b.code, "name": b.name} for b in gateway.banks(kind)]
        except paystack.GatewayError as error:
            raise ApiError(
                "We couldn’t reach Paystack. Please try again.",
                code="payment_provider_error",
                status=502,
            ) from error
        cache.set(key, cached, 24 * 3600)
    return cached


def save_settlement(school, data: dict, *, account, request=None) -> OnlinePaymentSetup:
    """Create or change the school's subaccount. data: kind, bank_code, account_number,
    business_name, password (checked by the view)."""
    gateway = _gateway()
    if gateway is None:
        raise ApiError(
            "Online payment isn’t set up on the server yet.",
            code="online_payments_unavailable",
            status=503,
        )
    if not _fees_on(school):
        raise Conflict("Turn on the Fees module first.", code="module_off")
    kind = data["kind"]
    if kind not in KINDS:
        raise _field("kind", "Choose Mobile Money or a bank.")
    choices = {row["code"]: row["name"] for row in banks(kind)}
    bank_code = data["bank_code"]
    if bank_code not in choices:
        raise _field("bank_code", "Choose the network or bank from the list.")
    number = "".join(ch for ch in data["account_number"] if ch.isdigit())
    if kind == "mobile_money":
        if number.startswith("233") and len(number) == 12:
            number = "0" + number[3:]
        if len(number) != 10 or not number.startswith("0"):
            raise _field("account_number", "Enter the 10-digit Mobile Money number.")
    elif not 9 <= len(number) <= 20:
        raise _field("account_number", "Enter the account number (digits only).")
    business = (data.get("business_name") or "").strip() or school.name
    found = setup()
    try:
        if found.subaccount_code:
            made = gateway.update_subaccount(
                found.subaccount_code,
                business_name=business,
                bank_code=bank_code,
                account_number=number,
                active=True,
            )
        else:
            made = gateway.create_subaccount(
                business_name=business,
                bank_code=bank_code,
                account_number=number,
                percentage_charge=float(settings.FEE_PAYMENTS_PLATFORM_PERCENT),
                email=getattr(account.user, "email", "") or "",
                metadata={"school": school.slug, "school_pk": school.pk},
            )
    except paystack.GatewayError as error:
        if error.retryable:
            raise ApiError(
                "We couldn’t reach Paystack. Please try again.",
                code="payment_provider_error",
                status=502,
            ) from error
        raise _field("account_number", f"Paystack refused this account: {error}") from error
    with atomic():
        found.enabled = True
        found.subaccount_code = made.code
        found.kind = kind
        found.bank_code = bank_code
        found.bank_name = made.bank_name or choices[bank_code]
        found.account_number = number
        found.account_name = made.account_name
        found.business_name = business
        found.changed_by = account.user
        found.save()
        record_event(
            "fees.online_payments_set_up",
            actor=account.user,
            target=found,
            summary=f"Parents’ payments settle to {found.bank_name} {_masked(number)}",
            request=request,
        )
    _tell_admins(school, account, f"{found.bank_name} {_masked(number)}")
    return found


def turn_off(school, *, account, request=None) -> OnlinePaymentSetup:
    found = setup()
    if not found.enabled:
        return found
    gateway = _gateway()
    if gateway is not None and found.subaccount_code:
        try:
            gateway.update_subaccount(
                found.subaccount_code, business_name=found.business_name, active=False
            )
        except paystack.GatewayError:
            logger.warning("Couldn't deactivate subaccount %s", found.subaccount_code)
    with atomic():
        found.enabled = False
        found.changed_by = account.user
        found.save(update_fields=["enabled", "changed_by", "updated_at"])
        record_event(
            "fees.online_payments_off",
            actor=account.user,
            target=found,
            summary="Parents can’t pay online any more",
            request=request,
        )
    return found


def _tell_admins(school, account, where: str) -> None:
    """A change of settlement account is worth every admin knowing about."""
    from apps.access.models import SchoolAccount
    from apps.access.permissions import ADMIN_ROLE_KEYS
    from apps.communication.services import notify as notifier
    from apps.notifications.events import PAYMENT_ACCOUNT_CHANGED

    admins = list(
        SchoolAccount.objects.select_related("user", "role").filter(
            role__key__in=ADMIN_ROLE_KEYS, status=SchoolAccount.Status.ACTIVE
        )
    )
    if admins:
        notifier.notify(
            school,
            PAYMENT_ACCOUNT_CHANGED,
            accounts=admins,
            title="Parents’ online payments: account changed",
            body=f"{account.user.full_name} set payments to settle to {where}.",
            link="/settings/integrations",
            dedupe=f"settlement:{timezone.now():%Y%m%d%H%M%S}",
        )


# --- A parent pays ----------------------------------------------------------------------------


def _is_payer(account, invoice: Invoice) -> bool:
    if account is None or account.role.kind != "parent":
        return False
    return invoice.student.guardian_links.filter(guardian__account=account).exists()


def open_to_parents(school) -> bool:
    """Can parents at this school pay online at all?"""
    if _gateway() is None or not _fees_on(school):
        return False
    found = setup()
    return found.enabled and bool(found.subaccount_code)


def _why_not(school, invoice: Invoice) -> str | None:
    if _gateway() is None or not _fees_on(school):
        return "Online payment isn’t available at this school yet."
    found = setup()
    if not found.enabled or not found.subaccount_code:
        return "The school hasn’t set up online payment yet. Pay at the fees office."
    if invoice.state != Invoice.State.ISSUED or invoice.balance <= rules.ZERO:
        return "There’s nothing to pay on this invoice."
    return None


def _early(invoice: Invoice) -> tuple[Decimal, object]:
    """The early-payment saving for clearing the balance today (as payments.record works
    it out when that amount arrives)."""
    if invoice.lines.filter(kind="discount", discount__rule="early_payment").exists():
        return rules.ZERO, None
    discount = discounts.early_payment(invoice.term)
    if discount is None or discount.kind != "percent":
        return rules.ZERO, None
    off = rules.early_discount(
        invoice.balance,
        rate=discount.value,
        until=discount.early_until,
        paid_on=timezone.localdate(),
    )
    return (off, discount) if off > rules.ZERO else (rules.ZERO, None)


def _choices(invoice: Invoice) -> list[dict]:
    """Amounts to offer: the balance, an early-payment price, the next instalment."""
    balance = invoice.balance
    allow_part = invoice.structure.allow_part_payments if invoice.structure else True
    found = [{"key": "balance", "label": "The full balance", "amount": balance}]
    off, discount = _early(invoice)
    if off > rules.ZERO and discount is not None:
        found.insert(
            0,
            {
                "key": "early",
                "label": f"Pay it all by {discount.early_until:%d %b} and save {rules.cedis(off)}",
                "amount": balance - off,
            },
        )
    plan = invoice.plans.order_by("-created_at").first()
    if allow_part and plan:
        paid = invoice.paid
        running = rules.ZERO
        for row in plan.instalments:
            running += rules.money(row["amount"])
            if running > paid:
                due = min(running - paid, balance)
                if due < balance:
                    found.append(
                        {
                            "key": "instalment",
                            "label": f"The instalment due {row['due_on']}",
                            "amount": due,
                            "due_on": row["due_on"],
                        }
                    )
                break
    return found


def options(school, invoice: Invoice, account) -> dict:
    reason = _why_not(school, invoice)
    if reason is None and not _is_payer(account, invoice):
        reason = "Only the child’s parents or guardians can pay online."
    allow_part = invoice.structure.allow_part_payments if invoice.structure else True
    pending = (
        invoice.checkouts.filter(
            status=OnlineCheckout.Status.PENDING,
            started_by=account.user,
            created_at__gte=timezone.now() - timedelta(hours=1),
        ).first()
        if account
        else None
    )
    return {
        "available": reason is None,
        "reason": reason,
        "balance": invoice.balance,
        "allow_part": allow_part,
        "minimum": MINIMUM if allow_part else invoice.balance,
        "choices": _choices(invoice) if reason is None else [],
        "methods": [
            {"key": "momo", "label": "Mobile Money"},
            {"key": "card", "label": "Card"},
        ],
        "pending": {
            "reference": pending.reference,
            "amount": pending.amount,
            "created_at": pending.created_at,
        }
        if pending
        else None,
    }


def _payer_email(account, school) -> str:
    email = (account.user.email or "").strip()
    if email:
        return email
    from apps.school.services.profile import profile

    office = (profile(school).email or "").strip()
    return office or f"payments+{school.slug}@{settings.TENANT_ROOT_DOMAIN}"


def start(school, invoice: Invoice, *, account, amount, method: str, request=None) -> dict:
    reason = _why_not(school, invoice)
    if reason:
        raise Conflict(reason, code="online_payments_unavailable")
    if not _is_payer(account, invoice):
        raise ApiError(
            "Only the child’s parents or guardians can pay online.",
            code="permission_denied",
            status=403,
        )
    if method not in paystack.CHANNELS:
        raise _field("method", "Choose Mobile Money or card.")
    amount = rules.money(amount)
    allow_part = invoice.structure.allow_part_payments if invoice.structure else True
    off, _ = _early(invoice)
    early_price = invoice.balance - off if off > rules.ZERO else None
    if amount != early_price:
        problem = rules.payment_problem(amount, balance=invoice.balance, allow_part=allow_part)
        if problem:
            raise _field("amount", problem)
        if amount < MINIMUM:
            raise _field("amount", f"Pay at least {rules.cedis(MINIMUM)}.")
    if not cache.add(f"fees:pay-online:{account.pk}:{invoice.pk}:{amount}:{method}", 1, 5):
        # A double tap: the first one is already on its way to Paystack.
        raise Conflict("You’ve just started this payment. Wait a moment.", code="too_soon")

    found = setup()
    reference = f"{PREFIX}-{school.pk}-{secrets.token_hex(8)}"
    email = _payer_email(account, school)
    link = settings.SCHOOL_URL_TEMPLATE.format(slug=school.slug) + (
        f"/parent/fees/{invoice.public_id}?checkout={reference}"
    )
    try:
        started = _gateway().initialize(
            email=email,
            amount=int((amount * 100).to_integral_value()),
            reference=reference,
            callback_url=link,
            channels=paystack.CHANNELS[method],
            metadata={
                "kind": "school_fees",
                "school": school.slug,
                "invoice": invoice.number,
                "student": invoice.student.short_name,
            },
            subaccount=found.subaccount_code,
            bearer=settings.FEE_PAYMENTS_BEARER,
        )
    except paystack.GatewayError as error:
        logger.warning("Paystack initialize failed for %s: %s", invoice.number, error)
        raise ApiError(
            "We couldn’t reach the payment provider. Please try again.",
            code="payment_provider_error",
            status=502,
        ) from error
    checkout = OnlineCheckout.objects.create(
        reference=started.reference or reference,
        invoice=invoice,
        amount=amount,
        method=method,
        email=email,
        authorization_url=started.authorization_url,
        started_by=account.user,
    )
    return {
        "reference": checkout.reference,
        "authorization_url": checkout.authorization_url,
        "amount": checkout.amount,
    }


# --- Counting the money ------------------------------------------------------------------------


def _network(bank: str) -> str:
    text = bank.strip().lower()
    for key, network in NETWORK_CODES.items():
        if text.startswith(key):
            return network
    return ""


def _attention(school, checkout: OnlineCheckout, problem: str, amount: Decimal) -> None:
    """Money arrived but can't be put on the invoice: the fees office must sort it out."""
    checkout.status = OnlineCheckout.Status.ATTENTION
    checkout.problem = problem[:300]
    checkout.paid_amount = amount
    checkout.checked_at = timezone.now()
    checkout.save()
    record_event(
        "fees.online_payment_problem",
        actor_label="Paystack",
        target=checkout.invoice,
        summary=f"{rules.cedis(amount)} paid online ({checkout.reference}): {problem}"[:300],
    )
    from apps.communication.services import notify as notifier
    from apps.notifications.events import PAYMENT_RECEIVED_SCHOOL

    staff = notifier.staff_with("fees", "view", whole_school=True)
    if staff:
        notifier.notify(
            school,
            PAYMENT_RECEIVED_SCHOOL,
            accounts=staff,
            title=f"Online payment to check: {rules.cedis(amount)}",
            body=f"{checkout.invoice.number} · {problem}"[:300],
            link=f"/fees/invoices/{checkout.invoice.public_id}",
            dedupe=f"online-attention:{checkout.pk}",
        )


def find(reference: str) -> OnlineCheckout:
    found = (
        OnlineCheckout.objects.select_related("invoice__student", "invoice__structure", "payment")
        .filter(reference=reference)
        .first()
    )
    if found is None:
        raise NotFoundError("We couldn’t find that payment.")
    return found


def confirm(school, reference: str) -> OnlineCheckout:
    """Ask Paystack how a checkout went; record the payment once if it succeeded."""
    from .payments import record

    checkout = find(reference)
    if checkout.status in (OnlineCheckout.Status.PAID, OnlineCheckout.Status.ATTENTION):
        return checkout
    gateway = _gateway()
    if gateway is None:
        raise ApiError(
            "Online payment isn’t available right now.",
            code="online_payments_unavailable",
            status=503,
        )
    try:
        result = gateway.verify(checkout.reference)
    except paystack.GatewayError as error:
        if error.retryable:
            raise ApiError(
                "We couldn’t reach the payment provider. Please try again.",
                code="payment_provider_error",
                status=502,
            ) from error
        result = paystack.Verification(
            reference=checkout.reference, status="failed", gateway_response=str(error)
        )

    now = timezone.now()
    with atomic():
        locked = (
            # Lock the checkout row only: Postgres can't lock the empty side of an outer join
            # (payment is null until it's paid).
            OnlineCheckout.objects.select_for_update(of=("self",))
            .select_related("invoice__student", "invoice__structure", "payment")
            .get(pk=checkout.pk)
        )
        if locked.status != OnlineCheckout.Status.PENDING:
            return locked
        locked.checked_at = now
        locked.gateway_response = (result.gateway_response or result.status)[:200]
        if result.status == "success" and result.currency == "GHS" and result.amount > 0:
            paid = rules.money(Decimal(result.amount) / 100)
            locked.paid_amount = paid
            if result.fees is not None:
                locked.provider_fee = rules.money(Decimal(result.fees) / 100)
            received = (
                timezone.localdate(result.paid_at) if result.paid_at else timezone.localdate()
            )
            method = "momo" if result.channel == "mobile_money" else "card"
            try:
                payment = record(
                    school,
                    locked.invoice,
                    {
                        "amount": paid,
                        "method": method,
                        "network": _network(result.bank) if method == "momo" else "",
                        "reference": locked.reference,
                        "paid_on": min(received, timezone.localdate()),
                        "note": "Paid online through Paystack",
                        "online": True,
                    },
                    account=None,
                )
            except Conflict as error:
                existing = Payment.objects.filter(
                    reference=locked.reference, state=Payment.State.RECORDED
                ).first()
                if existing is None:
                    _attention(school, locked, str(error.detail), paid)
                    return locked
                payment = existing
            except ApiError as error:
                _attention(school, locked, str(error.detail), paid)
                return locked
            locked.status = OnlineCheckout.Status.PAID
            locked.payment = payment
        elif result.status == "success":  # wrong currency or no amount: never counted
            logger.error(
                "Paystack %s: success with %s %s", locked.reference, result.amount, result.currency
            )
            locked.status = OnlineCheckout.Status.FAILED
        elif result.status in {"failed", "reversed"}:
            locked.status = OnlineCheckout.Status.FAILED
        elif now - locked.created_at > STALE_AFTER:
            locked.status = OnlineCheckout.Status.ABANDONED
        locked.save()
    return locked


def checkout_data(checkout: OnlineCheckout) -> dict:
    invoice = checkout.invoice
    invoice.refresh_from_db()
    payment = checkout.payment
    return {
        "reference": checkout.reference,
        "status": checkout.status,
        "status_label": checkout.get_status_display(),
        "amount": checkout.amount,
        "method": checkout.method,
        "message": checkout.gateway_response
        if checkout.status == OnlineCheckout.Status.FAILED
        else checkout.problem,
        "invoice": {
            "id": str(invoice.public_id),
            "number": invoice.number,
            "balance": invoice.balance,
        },
        "payment": {"id": str(payment.public_id), "receipt_number": payment.receipt_number}
        if payment
        else None,
    }


def school_pk(reference: str) -> int | None:
    """KF-<school id>-<random> → the school id; None if it isn't a fee payment."""
    parts = reference.split("-")
    if len(parts) != 3 or parts[0] != PREFIX or not parts[1].isdigit():
        return None
    return int(parts[1])


def confirm_from_webhook(reference: str) -> None:
    """Paystack said charge.success for a fee payment: check it in its school's database."""
    from apps.tenancy.scope import school_scope

    pk = school_pk(reference)
    if pk is None:
        return
    with school_scope(pk) as school:
        if OnlineCheckout.objects.filter(reference=reference).exists():
            confirm(school, reference)


def reconcile(school, now=None) -> int:
    """Checkouts nobody came back from (the hourly job, per school)."""
    now = now or timezone.now()
    paid = 0
    pending = OnlineCheckout.objects.filter(
        status=OnlineCheckout.Status.PENDING, created_at__lte=now - CHECK_AFTER
    ).order_by("created_at")
    for checkout in pending[:200]:
        try:
            if confirm(school, checkout.reference).status == OnlineCheckout.Status.PAID:
                paid += 1
        except Exception:
            logger.warning("Couldn't check fee payment %s", checkout.reference, exc_info=True)
    return paid

"""Billing jobs: the daily run, checking Paystack, and the messages to schools and staff.

Every job works on the platform database (use_platform_database), so billing emails and
SMS appear in the console's message log, never a school's.
"""

import logging

from celery import shared_task
from django.conf import settings
from django.utils import timezone

from apps.messaging.errors import SendError, retry_delay
from apps.tenancy.context import use_platform_database

logger = logging.getLogger(__name__)
MAX_RETRIES = 6


def _retry_or_log(task, error: SendError, what: str) -> None:
    if error.retryable and task.request.retries < MAX_RETRIES:
        raise task.retry(exc=error, countdown=retry_delay(task.request.retries)) from error
    logger.error("%s not sent: %s", what, error)


@shared_task(soft_time_limit=1800, time_limit=1900)
def run_billing() -> dict:
    """Celery beat, every morning at 06:05."""
    from .services import lifecycle

    with use_platform_database():
        result = lifecycle.run()
    logger.info("Billing run: %s", result)
    return result


@shared_task(soft_time_limit=600, time_limit=660)
def reconcile_checkouts() -> int:
    """Celery beat, every 15 minutes: Paystack checkouts nobody came back from."""
    from .services import checkout

    with use_platform_database():
        return checkout.reconcile()


# --- messages to schools --------------------------------------------------------------------

SUBJECT_KIND = {
    "issued": "billing_invoice",
    "reminder": "billing_reminder",
    "overdue": "billing_overdue",
    "read_only": "billing_read_only",
}


def invoice_context(invoice) -> dict:
    from . import rules
    from .services import common

    school = invoice.school
    who = common.contact(school)
    return {
        "school_name": school.name,
        "contact_name": who["name"],
        "invoice": invoice,
        "number": invoice.number,
        "period": invoice.period_label,
        "plan": invoice.plan.label if invoice.plan else "",
        "total": rules.cedis(invoice.total),
        "balance": rules.cedis(invoice.balance),
        "due_on": rules.day_month_year(invoice.due_on),
        "grace_ends_on": rules.day_month_year(invoice.grace_ends_on),
        "grace_days": invoice.plan.grace_days if invoice.plan else 0,
        "students": invoice.students,
        "pay_url": common.school_link(school),
    }


@shared_task(bind=True, max_retries=MAX_RETRIES)
def send_invoice_message(
    self, invoice_pk: int, kind: str, days: int | None = None, stamp: str = ""
) -> None:
    """issued (PDF attached), reminder (PDF attached), overdue, read_only.

    days: for a reminder, how many days are left (0 = due today). stamp: tells one reminder
    from another, so each is sent once.
    """
    from apps.messaging.services import send_email, send_sms

    from . import rules
    from .models import Invoice
    from .pdf import invoice_pdf
    from .services import common

    with use_platform_database():
        invoice = Invoice.objects.select_related("school", "plan").filter(pk=invoice_pk).first()
        if invoice is None or invoice.state != Invoice.State.OPEN:
            return
        if kind != "issued" and invoice.balance <= 0:
            return  # paid in the meantime
        who = common.contact(invoice.school)
        context = invoice_context(invoice)
        key = f"billing:{invoice.number}:{kind}:{stamp if kind == 'reminder' else ''}"
        try:
            if who["email"]:
                attachments = None
                if kind in {"issued", "reminder"}:
                    attachments = [
                        (f"{invoice.number}.pdf", invoice_pdf(invoice), "application/pdf")
                    ]
                send_email(
                    to=[who["email"]],
                    template=SUBJECT_KIND[kind],
                    context=context,
                    purpose=f"billing.{kind}",
                    idempotency_key=f"{key}:email",
                    attachments=attachments,
                )
            if who["phone"] and kind in {"reminder", "overdue", "read_only"}:
                if kind == "reminder":
                    left = (
                        days if days is not None else (invoice.due_on - timezone.localdate()).days
                    )
                    text = rules.reminder_sms(
                        product=settings.PRODUCT_NAME,
                        school=invoice.school.name,
                        number=invoice.number,
                        balance=invoice.balance,
                        due=invoice.due_on,
                        days=max(left, 0),
                    )
                elif kind == "read_only":
                    text = (
                        f"{settings.PRODUCT_NAME}: {invoice.school.name} is now read-only: "
                        f"invoice {invoice.number} ({rules.ghs(invoice.balance)}) is unpaid. "
                        "Your data is safe. Renew in Settings > Subscription."
                    )
                else:
                    text = (
                        f"{settings.PRODUCT_NAME}: invoice {invoice.number} for "
                        f"{invoice.school.name} ({rules.ghs(invoice.balance)}) is overdue. "
                        "Please pay to keep your account."
                    )
                send_sms(
                    to=[who["phone"]],
                    message=text,
                    purpose=f"billing.{kind}",
                    idempotency_key=f"{key}:sms",
                )
        except SendError as error:
            _retry_or_log(self, error, f"Billing {kind} for {invoice.number}")


@shared_task(bind=True, max_retries=MAX_RETRIES)
def send_receipt(self, payment_pk: int) -> None:
    from apps.messaging.services import send_email

    from . import rules
    from .models import Payment
    from .pdf import invoice_pdf
    from .services import common

    with use_platform_database():
        payment = (
            Payment.objects.select_related("invoice__school", "invoice__plan")
            .filter(pk=payment_pk, state=Payment.State.RECORDED)
            .first()
        )
        if payment is None:
            return
        invoice = payment.invoice
        who = common.contact(invoice.school)
        if not who["email"]:
            return
        context = invoice_context(invoice) | {
            "receipt_number": payment.receipt_number,
            "amount": rules.cedis(payment.amount),
            "received_on": rules.day_month_year(payment.received_on),
            "method": rules.METHODS.get(payment.method, payment.method),
            "reference": payment.reference,
            "paid_in_full": invoice.balance <= 0,
        }
        try:
            send_email(
                to=[who["email"]],
                template="billing_receipt",
                context=context,
                purpose="billing.receipt",
                idempotency_key=f"billing:receipt:{payment.receipt_number}",
                attachments=[(f"{invoice.number}.pdf", invoice_pdf(invoice), "application/pdf")],
            )
        except SendError as error:
            _retry_or_log(self, error, f"Receipt {payment.receipt_number}")


@shared_task(bind=True, max_retries=MAX_RETRIES)
def send_school_message(self, school_pk: int, kind: str) -> None:
    """restored: full access is back."""
    from apps.messaging.services import send_email
    from apps.tenancy.models import School

    from .services import common

    with use_platform_database():
        school = School.objects.filter(pk=school_pk).first()
        if school is None:
            return
        who = common.contact(school)
        if not who["email"]:
            return
        try:
            send_email(
                to=[who["email"]],
                template="billing_restored",
                context={
                    "school_name": school.name,
                    "contact_name": who["name"],
                    "school_url": common.school_link(school, ""),
                },
                purpose=f"billing.{kind}",
                idempotency_key=f"billing:{school.slug}:{kind}:{timezone.now():%Y%m%d%H%M}",
            )
        except SendError as error:
            _retry_or_log(self, error, f"Billing {kind} for {school.slug}")


# --- console notifications --------------------------------------------------------------------


def staff_alert_context(invoice_pk: int) -> dict | None:
    from .models import Invoice
    from .services import common

    invoice = Invoice.objects.select_related("school", "plan").filter(pk=invoice_pk).first()
    if invoice is None:
        return None
    return invoice_context(invoice) | {"console_url": common.console_link(invoice)}


def _staff(permission: str):
    from apps.console.selectors import staff_with_permission

    return [account.user for account in staff_with_permission(permission)]


@shared_task
def notify_overdue(invoice_pk: int) -> None:
    from apps.notifications import events
    from apps.notifications.services import EmailSpec, notify

    from . import rules
    from .models import Invoice
    from .services import common

    with use_platform_database():
        invoice = Invoice.objects.select_related("school").filter(pk=invoice_pk).first()
        if invoice is None:
            return
        notify(
            events.INVOICE_OVERDUE,
            recipients=_staff(events.EVENTS[events.INVOICE_OVERDUE].audience_permission),
            title=f"{invoice.school.name} · grace period ended",
            body=f"{invoice.number} · {rules.cedis(invoice.balance)} unpaid",
            link=common.console_link(invoice),
            action_label="View invoice",
            target=invoice,
            dedupe_key=f"{invoice.number}:grace",
            email=EmailSpec(
                template="billing_staff_overdue",
                context_builder="apps.billing.tasks.staff_alert_context",
                builder_kwargs={"invoice_pk": invoice.pk},
            ),
        )


@shared_task
def notify_payment(payment_pk: int) -> None:
    from apps.notifications import events
    from apps.notifications.services import notify

    from . import rules
    from .models import Payment
    from .services import common

    with use_platform_database():
        payment = (
            Payment.objects.select_related("invoice__school", "invoice__plan")
            .filter(pk=payment_pk)
            .first()
        )
        if payment is None:
            return
        invoice = payment.invoice
        notify(
            events.PAYMENT_RECEIVED,
            recipients=_staff(events.EVENTS[events.PAYMENT_RECEIVED].audience_permission),
            title=f"Payment received · {rules.cedis_short(payment.amount)}",
            body=f"{invoice.school.name} · {invoice.plan or invoice.number}",
            link=common.console_link(invoice),
            action_label="View invoice",
            target=invoice,
            dedupe_key=payment.receipt_number,
        )


@shared_task
def notify_trial_ending(subscription_pk: int) -> None:
    from apps.notifications import events
    from apps.notifications.services import notify
    from apps.tenancy.models import Subscription

    from . import rules

    with use_platform_database():
        subscription = (
            Subscription.objects.select_related("school").filter(pk=subscription_pk).first()
        )
        if subscription is None or not subscription.trial_ends_on:
            return
        notify(
            events.TRIAL_ENDING,
            recipients=_staff(events.EVENTS[events.TRIAL_ENDING].audience_permission),
            title=f"{subscription.school.name} · trial ends "
            f"{rules.day_month_year(subscription.trial_ends_on)}",
            body=f"{subscription.plan.label} · first invoice goes out before then",
            link=f"{settings.CONSOLE_URL}/schools/{subscription.school.public_id}",
            action_label="View school",
            target=subscription.school,
            dedupe_key=f"{subscription.school.slug}:{subscription.trial_ends_on.isoformat()}",
        )

"""Fee reminders (08/14 "Send reminder" / "Remind all"): an SMS to the primary guardian, at
most once a day per invoice, logged so the list shows "Last reminder"."""

from django.utils import timezone

from apps.audit.services import record_event
from apps.core.errors import Conflict

from ..models import Invoice, Reminder
from . import invoices


def remind(school, invoice_list, *, by=None, request=None) -> dict:
    today = timezone.localdate()
    sent = skipped = 0
    for invoice in invoice_list:
        if invoice.state != Invoice.State.ISSUED or invoice.balance <= 0:
            skipped += 1
            continue
        if invoice.reminders.filter(created_at__date=today).exists():
            skipped += 1
            continue
        from apps.communication.services.outbox import tell_guardian

        told = tell_guardian(
            school,
            invoice.student,
            "fee_reminder",
            invoices.values(invoice),
            key=f"fees.reminder:{invoice.pk}:{today.isoformat()}",
            event=None,
            email=False,
        )
        if told.sms:
            Reminder.objects.create(invoice=invoice, channel="sms", sent_by=by)
            sent += 1
        else:
            skipped += 1
    if sent:
        record_event(
            "fees.reminders_sent", actor=by, summary=f"{sent} fee reminders", request=request
        )
    return {"sent": sent, "skipped": skipped}


def remind_one(school, invoice: Invoice, *, by=None, request=None) -> dict:
    if invoice.reminders.filter(created_at__date=timezone.localdate()).exists():
        raise Conflict("A reminder was already sent today for this invoice.", code="reminded_today")
    return remind(school, [invoice], by=by, request=request)

"""Background job: tell the team about a new contact message."""

import logging

from celery import shared_task
from django.conf import settings

from apps.core.ghana import format_ghana_phone
from apps.messaging.errors import SendError, retry_delay
from apps.messaging.services import send_email

from .models import ContactMessage
from .options import topic_label

logger = logging.getLogger(__name__)

MAX_RETRIES = 6


@shared_task(bind=True, max_retries=MAX_RETRIES)
def notify_team(self, pk: int) -> None:
    message = ContactMessage.all_objects.filter(pk=pk).first()
    if message is None:
        return
    recipients = settings.CONTACT_ALERT_EMAILS
    if not recipients:
        logger.warning(
            "New contact message %s, but CONTACT_ALERT_EMAILS is empty: no one was emailed.",
            message.reference,
        )
        return
    is_email = message.reply_channel == ContactMessage.ReplyChannel.EMAIL
    context = {
        "message": message,
        "topic": topic_label(message.topic),
        "reply_to_display": message.reply_to if is_email else format_ghana_phone(message.reply_to),
        "reply_by_email": is_email,
        "admin_url": (
            f"{settings.API_PUBLIC_URL}/{settings.ADMIN_URL}contact/contactmessage/"
            f"{message.pk}/change/"
        ),
    }
    try:
        send_email(
            to=recipients,
            template="contact_team_alert",
            context=context,
            purpose="contact.team_alert",
            idempotency_key=f"contact:{message.reference}:team_alert",
            reply_to=[message.reply_to] if is_email else None,
        )
    except SendError as error:
        if error.retryable and self.request.retries < MAX_RETRIES:
            raise self.retry(exc=error, countdown=retry_delay(self.request.retries)) from error
        logger.error("Team alert for %s not sent: %s", message.reference, error)

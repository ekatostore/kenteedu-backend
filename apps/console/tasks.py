"""Emails for invitations and 2-step resets."""

import logging

from celery import shared_task

from apps.messaging.errors import SendError, retry_delay
from apps.messaging.services import send_email

from .models import SETUP_LINK_HOURS, StaffSetupLink

logger = logging.getLogger(__name__)
MAX_RETRIES = 6


@shared_task(bind=True, max_retries=MAX_RETRIES)
def send_setup_email(self, link_id: int, url: str, inviter_name: str) -> None:
    link = StaffSetupLink.objects.filter(pk=link_id).first()
    if link is None or not link.is_usable():
        return  # revoked or replaced before the email went out
    is_invite = link.purpose == StaffSetupLink.Purpose.INVITE
    try:
        send_email(
            to=[link.email],
            template="staff_invitation" if is_invite else "staff_two_step_reset",
            context={
                "link": link,
                "url": url,
                "inviter_name": inviter_name,
                "hours": SETUP_LINK_HOURS,
            },
            purpose="console.invitation" if is_invite else "console.two_step_reset",
            # One email per token: a resend creates a new token, so a new email.
            idempotency_key=f"console:setup:{link.token_hash}",
            redact_body=True,
        )
    except SendError as error:
        if error.retryable and self.request.retries < MAX_RETRIES:
            raise self.retry(exc=error, countdown=retry_delay(self.request.retries)) from error
        logger.error("Setup email for %s not sent: %s", link.email, error)

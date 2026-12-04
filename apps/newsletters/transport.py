"""Handing newsletters to Resend, up to 100 at a time.

Each person's copy differs (their own unsubscribe link and List-Unsubscribe header), which
Anymail's batch sending can't do for Resend, so this calls Resend's batch API itself:
POST /emails/batch with up to 100 emails, each with its own html, headers and tags, and an
Idempotency-Key so a retried chunk is never sent twice. With any other email backend (the
terminal locally, the test outbox) each copy goes through Django's mail as usual.
"""

import logging
import uuid
from dataclasses import dataclass, field

import requests
from django.conf import settings
from django.core.mail import EmailMultiAlternatives

from apps.messaging.errors import SendError

logger = logging.getLogger(__name__)
BATCH_SIZE = 100


@dataclass
class Email:
    to: str
    subject: str
    html: str
    text: str
    from_email: str
    reply_to: str = ""
    headers: dict = field(default_factory=dict)
    tags: dict = field(default_factory=dict)  # Resend tags: letters, digits, _ and - only


def uses_resend() -> bool:
    return settings.MAILERS["default"].get("BACKEND", "").startswith("anymail.backends.resend")


def configured() -> bool:
    return bool(settings.NEWSLETTER_FROM_EMAIL)


def send(emails: list[Email], *, key: str) -> list[str]:
    """Returns the provider's message id for each email, in order. Raises SendError."""
    if not emails:
        return []
    if len(emails) > BATCH_SIZE:
        raise ValueError(f"At most {BATCH_SIZE} emails per call.")
    from apps.messaging.demo import is_demo_email

    # A demo school's @example.com addresses (apps.messaging.demo) are never sent.
    real = [email for email in emails if not is_demo_email(email.to)]
    ids = iter((_resend(real, key=key) if uses_resend() else _django(real)) if real else [])
    return [
        f"demo-{uuid.uuid4().hex}" if is_demo_email(email.to) else next(ids) for email in emails
    ]


def _resend(emails: list[Email], *, key: str) -> list[str]:
    api_key = settings.ANYMAIL.get("RESEND_API_KEY", "")
    payload = []
    for email in emails:
        item = {
            "from": email.from_email,
            "to": [email.to],
            "subject": email.subject,
            "html": email.html,
            "text": email.text,
            "headers": email.headers,
            "tags": [{"name": k, "value": v} for k, v in email.tags.items()],
        }
        if email.reply_to:
            item["reply_to"] = [email.reply_to]
        payload.append(item)
    try:
        response = requests.post(
            f"{settings.RESEND_API_URL.rstrip('/')}/emails/batch",
            json=payload,
            headers={"Authorization": f"Bearer {api_key}", "Idempotency-Key": key[:256]},
            timeout=settings.NEWSLETTER_TIMEOUT_SECONDS,
        )
    except requests.RequestException as error:
        raise SendError(f"Resend couldn’t be reached: {error}", retryable=True) from error
    if response.status_code >= 400:
        retryable = response.status_code == 429 or response.status_code >= 500
        detail = response.text[:300]
        raise SendError(
            f"Resend answered {response.status_code}: {detail}",
            retryable=retryable,
            status_code=response.status_code,
        )
    try:
        data = response.json().get("data") or []
        ids = [str(item.get("id", "")) for item in data]
    except (ValueError, AttributeError) as error:
        raise SendError("Resend’s answer couldn’t be read.", retryable=False) from error
    if len(ids) != len(emails):
        logger.warning("Resend returned %s ids for %s emails", len(ids), len(emails))
        ids = (ids + [""] * len(emails))[: len(emails)]
    return ids


def _django(emails: list[Email]) -> list[str]:
    ids = []
    for email in emails:
        message = EmailMultiAlternatives(
            subject=email.subject,
            body=email.text,
            from_email=email.from_email,
            to=[email.to],
            reply_to=[email.reply_to] if email.reply_to else None,
            headers=email.headers,
        )
        message.attach_alternative(email.html, "text/html")
        try:
            message.send()
        except OSError as error:
            raise SendError(str(error), retryable=True) from error
        ids.append(f"local-{uuid.uuid4().hex}")
    return ids

import base64
import hashlib
import hmac
import logging
import time
from datetime import datetime

from django.conf import settings
from django.core.cache import cache
from django.db.models import F
from django.utils import timezone

from .models import NewsletterRecipient, Unsubscribe

logger = logging.getLogger(__name__)
TOLERANCE_SECONDS = 5 * 60
R = NewsletterRecipient.Status


def configured() -> bool:
    return bool(settings.RESEND_WEBHOOK_SECRET)


def verify(body: bytes, headers) -> bool:
    secret = settings.RESEND_WEBHOOK_SECRET
    message_id = headers.get("svix-id", "")
    stamp = headers.get("svix-timestamp", "")
    signatures = headers.get("svix-signature", "")
    if not (secret and message_id and stamp and signatures):
        return False
    try:
        if abs(time.time() - int(stamp)) > TOLERANCE_SECONDS:
            return False
        key = base64.b64decode(secret.removeprefix("whsec_"))
    except (ValueError, TypeError):
        return False
    signed = f"{message_id}.{stamp}.".encode() + body
    expected = base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()
    for part in signatures.split():
        version, _, value = part.partition(",")
        if version == "v1" and hmac.compare_digest(value, expected):
            return True
    return False


def seen(event_id: str) -> bool:
    return cache.get(f"newsletters:hook:{event_id}") is not None


def mark_seen(event_id: str) -> None:
    cache.set(f"newsletters:hook:{event_id}", 1, 3 * 24 * 3600)


def tags_of(data: dict) -> dict:
    tags = data.get("tags") or {}
    if isinstance(tags, list):
        return {t.get("name"): t.get("value") for t in tags if isinstance(t, dict)}
    return tags if isinstance(tags, dict) else {}


def _when(value) -> datetime:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return timezone.now()


def is_unsubscribe_link(url: str) -> bool:
    return "/newsletters/unsubscribe/" in (url or "")


def apply(kind: str, data: dict, at=None) -> str:
    from . import services, unsubscribe

    email_id = data.get("email_id") or ""
    person = NewsletterRecipient.objects.filter(message_id=email_id).first() if email_id else None
    if person is None:
        return "unknown"
    at = at or timezone.now()
    found = NewsletterRecipient.objects.filter(pk=person.pk)
    if kind == "email.delivered":
        found.filter(status=R.SENT).update(status=R.DELIVERED, delivered_at=at)
    elif kind == "email.opened":
        found.filter(status=R.SENT).update(status=R.DELIVERED, delivered_at=at)
        found.update(opens=F("opens") + 1)
        found.filter(opened_at__isnull=True).update(opened_at=at)
    elif kind == "email.clicked":
        link = (data.get("click") or {}).get("link", "")
        if is_unsubscribe_link(link):
            return "unsubscribe link"
        found.filter(status=R.SENT).update(status=R.DELIVERED, delivered_at=at)
        found.update(clicks=F("clicks") + 1)
        found.filter(clicked_at__isnull=True).update(clicked_at=at)
        found.filter(opened_at__isnull=True).update(opened_at=at)
        if link:
            services.count_click(person.newsletter_id, link[:2000])
    elif kind == "email.bounced":
        bounce = data.get("bounce") or {}
        found.update(status=R.BOUNCED, error=str(bounce.get("message") or "Bounced")[:300])
        unsubscribe.leave(person, reason=Unsubscribe.Reason.BOUNCED)
    elif kind == "email.complained":
        found.update(status=R.COMPLAINED)
        unsubscribe.leave(person, reason=Unsubscribe.Reason.COMPLAINED)
    elif kind in ("email.failed", "email.suppressed"):
        reason = (data.get("failed") or {}).get("reason") or (
            "Resend didn’t send it (the address is on its suppression list)."
            if kind == "email.suppressed"
            else "Resend couldn’t send it."
        )
        found.exclude(status__in=(R.BOUNCED, R.COMPLAINED)).update(
            status=R.FAILED, error=str(reason)[:300]
        )
    else:
        return "ignored"
    return "updated"


def handle(payload: dict) -> str:
    from .services import in_scope

    kind = payload.get("type", "")
    data = payload.get("data") or {}
    if not isinstance(data, dict) or not kind.startswith("email."):
        return "ignored"
    scope = tags_of(data).get("kd_scope")
    if not scope:
        return "not a newsletter"
    try:
        with in_scope(str(scope)):
            return apply(kind, data, _when(payload.get("created_at") or data.get("created_at")))
    except LookupError:
        return "school gone"

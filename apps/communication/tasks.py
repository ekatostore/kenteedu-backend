"""Background jobs: sending an announcement, and (every minute, from Celery beat) sending the
scheduled announcements that are due, school by school; phone notifications; and for chat
(C1) link previews and the nightly clean-up of messages older than the school keeps them."""

import logging

from celery import shared_task

from apps.messaging.errors import SendError, retry_delay
from apps.tenancy.scope import school_scope

logger = logging.getLogger(__name__)
MAX_RETRIES = 6


@shared_task(bind=True, max_retries=MAX_RETRIES, acks_late=True)
def send_announcement(self, school_pk: int, announcement_pk: int) -> dict | None:
    from .models import Announcement
    from .services import announcements

    with school_scope(school_pk) as school:
        announcement = Announcement.objects.filter(pk=announcement_pk).first()
        if announcement is None or announcement.status not in (
            Announcement.Status.SENDING,
            Announcement.Status.SENT,
        ):
            return None
        try:
            return announcements.deliver(school, announcement)
        except SendError as error:
            if error.retryable and self.request.retries < MAX_RETRIES:
                raise self.retry(exc=error, countdown=retry_delay(self.request.retries)) from error
            logger.error(
                "Announcement %s (school %s) not fully sent: %s", announcement_pk, school_pk, error
            )
            return None


@shared_task
def send_due_announcements() -> int:
    """Celery beat runs this every minute. One quick query per school."""
    from apps.tenancy import statuses
    from apps.tenancy.models import School

    from .services import announcements

    sent = 0
    schools = School.objects.filter(
        status__in=statuses.WRITABLE, database_status=statuses.DB_HEALTHY
    )
    for pk in schools.values_list("pk", flat=True):
        try:
            with school_scope(pk) as school:
                sent += announcements.send_due(school)
        except Exception:  # one school's problem mustn't stop the others
            logger.exception("Scheduled announcements failed for school %s", pk)
    return sent


@shared_task(acks_late=True)
def send_push(
    school_pk: int, account_ids: list[int], data: dict, key: str, urgency: str = "normal"
) -> int:
    """Phone notifications (P1) to each account's devices. Best effort: no retries (the
    in-app notification is already there); each account gets each push once."""
    from django.core.cache import cache

    from .services import push

    sent = 0
    with school_scope(school_pk):
        for account_id in account_ids:
            if not cache.add(f"push-sent:{school_pk}:{key}:{account_id}", 1, 2 * 24 * 3600):
                continue
            sent += push.deliver(account_id, data, urgency=urgency)
    return sent


@shared_task(acks_late=True)
def fetch_link_preview(school_pk: int, message_pk: int) -> bool:
    """C1: the title and description of the first link in a chat message (services/links.py
    keeps it to public web pages). Cached for a day per address."""
    import hashlib

    from django.core.cache import cache

    from . import rules
    from .models import ChatMessage
    from .services import chat, links

    with school_scope(school_pk) as school:
        message = ChatMessage.objects.select_related("conversation").filter(pk=message_pk).first()
        if message is None or message.deleted_at is not None:
            return False
        url = rules.first_link(message.body)
        if url is None:
            return False
        key = "chat:link:" + hashlib.sha256(url.encode()).hexdigest()
        found = cache.get(key)
        if found is None:
            found = links.fetch(url) or {}
            cache.set(key, found, 60 * 60 * 24)
        if not found:
            return False
        # The text may have been edited meanwhile: only if the link is still the first one.
        updated = ChatMessage.objects.filter(
            pk=message_pk, deleted_at__isnull=True, body=message.body
        ).update(link_preview=found)
        if updated:
            chat._live(school, message.conversation, {"kind": "changed"})
        return bool(updated)


@shared_task
def purge_old_messages() -> int:
    """Celery beat runs this each night: chat older than each school keeps it (C1)."""
    from apps.tenancy import statuses
    from apps.tenancy.models import School

    from .services import retention

    removed = 0
    schools = School.objects.filter(
        status__in=statuses.WRITABLE, database_status=statuses.DB_HEALTHY
    )
    for pk in schools.values_list("pk", flat=True):
        try:
            with school_scope(pk):
                removed += retention.purge()["messages"]
        except Exception:  # one school's problem mustn't stop the others
            logger.exception("Chat retention failed for school %s", pk)
    return removed

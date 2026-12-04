"""Keeping chat for as long as the school chose (C1; Settings → Chat, two years unless
changed). Each night, messages older than that go, with files no longer attached to anything
and reviewed reports. Messages with an open report stay until the report is reviewed."""

from datetime import timedelta

from django.db.models import Exists, OuterRef
from django.utils import timezone

from ..models import Announcement, Attachment, ChatMessage, ChatSettings, MessageReport

BATCH = 1000


def cutoff(settings: ChatSettings, *, now=None):
    if not settings.retention_days:
        return None  # keep everything
    return (now or timezone.now()) - timedelta(days=settings.retention_days)


def purge(*, now=None) -> dict:
    before = cutoff(ChatSettings.current(), now=now)
    if before is None:
        return {"messages": 0, "files": 0, "reports": 0}
    reported = MessageReport.objects.filter(
        status=MessageReport.Status.OPEN, message__isnull=False
    ).values("message_id")
    old = ChatMessage.objects.filter(created_at__lt=before).exclude(pk__in=reported)
    messages = 0
    while True:
        ids = list(old.values_list("pk", flat=True)[:BATCH])
        if not ids:
            break
        messages += (
            ChatMessage.objects.filter(pk__in=ids).delete()[1].get(ChatMessage._meta.label, 0)
        )
    reports = (
        MessageReport.objects.exclude(status=MessageReport.Status.OPEN)
        .filter(created_at__lt=before)
        .delete()[0]
    )
    # Announcements in the recycle bin still count: they can be restored.
    used = Exists(ChatMessage.objects.filter(attachment=OuterRef("pk"))) | Exists(
        Announcement.all_objects.filter(attachment=OuterRef("pk"))
    )
    files = 0
    loose = Attachment.objects.filter(created_at__lt=before).exclude(used)
    while True:
        ids = list(loose.values_list("pk", flat=True)[:BATCH])
        if not ids:
            break
        files += Attachment.objects.filter(pk__in=ids).delete()[0]
    return {"messages": messages, "files": files, "reports": reports}

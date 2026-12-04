"""Keeping the audit log for AUDIT_RETENTION_YEARS (7), as the console promises.

Once a month, each database's events older than that are written out, a calendar month per
file (JSON lines, gzipped, encrypted like backups) to backup storage under
audit/<database>/<YYYY-MM>.jsonl.gz.kebk, and only then deleted. Nothing is deleted unless
its file is safely stored first.
"""

import gzip
import json
import logging
import os
from datetime import datetime

from django.conf import settings
from django.db.models.functions import TruncMonth
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.audit.services import SYSTEM, record_event

from . import crypto, engine, storage

logger = logging.getLogger(__name__)
FIELDS = [
    "id",
    "occurred_at",
    "actor_id",
    "actor_label",
    "action",
    "target_type",
    "target_id",
    "target_label",
    "summary",
    "ip_address",
    "user_agent",
    "metadata",
]


def cutoff(now: datetime | None = None) -> datetime:
    now = now or timezone.now()
    years = settings.AUDIT_RETENTION_YEARS
    try:
        return now.replace(year=now.year - years)
    except ValueError:  # 29 February
        return now.replace(year=now.year - years, day=28)


def _key(database: str, month: datetime) -> str:
    return f"audit/{database}/{month:%Y-%m}.jsonl.gz.kebk"


def archive_old_events(database: str, *, now: datetime | None = None) -> int:
    """For the database currently in use (platform, or a school in school_scope)."""
    old = AuditEvent.objects.filter(occurred_at__lt=cutoff(now))
    months = sorted(
        {m for m in old.annotate(month=TruncMonth("occurred_at")).values_list("month", flat=True)}
    )
    if not months:
        return 0
    store = storage.get_storage()
    removed = 0
    for month in months:
        events = old.filter(occurred_at__gte=month, occurred_at__lt=_next_month(month))
        with engine.workdir() as folder:
            plain = os.path.join(folder, "events.jsonl.gz")
            ids = []
            with gzip.open(plain, "wt", encoding="utf-8") as out:
                for row in events.order_by("id").values(*FIELDS).iterator(chunk_size=2000):
                    out.write(json.dumps(row, default=str) + "\n")
                    ids.append(row["id"])
            sealed = os.path.join(folder, "events.kebk")
            crypto.encrypt_file(plain, sealed, engine.current_key())
            key = _key(database, month)
            store.put(key, sealed)
            if store.size(key) != os.path.getsize(sealed):
                raise storage.StorageError(f"{key} didn’t store correctly; nothing deleted.")
        # QuerySet.delete skips AuditEvent.delete (which refuses single deletes on purpose).
        for start in range(0, len(ids), 5000):
            AuditEvent.objects.filter(id__in=ids[start : start + 5000]).delete()
        removed += len(ids)
    record_event(
        "audit.retention",
        actor_label=SYSTEM,
        summary=f"{removed} events older than {settings.AUDIT_RETENTION_YEARS} years "
        f"moved to storage",
    )
    return removed


def _next_month(month: datetime) -> datetime:
    return (
        month.replace(year=month.year + 1, month=1)
        if month.month == 12
        else month.replace(month=month.month + 1)
    )

"""Backups and restores, in the platform database.

- Backup: one encrypted copy of a database (a school's, or the platform's when school is
  empty), with where it's stored and what's in it.
- Restore: putting a backup back (a restore, an unarchive, or the weekly drill), with its
  log, and the database it replaced, kept for a while so it can be undone.
"""

import uuid

from django.conf import settings
from django.db import models

from apps.core.models import TimeStampedModel


class Backup(TimeStampedModel):
    class Kind(models.TextChoices):
        SCHEDULED = "scheduled", "Nightly"
        MANUAL = "manual", "Manual"
        PRE_RESTORE = "pre_restore", "Before a restore"
        ARCHIVE = "archive", "Archive"

    class Status(models.TextChoices):
        RUNNING = "running", "Running"
        SUCCEEDED = "succeeded", "Succeeded"
        FAILED = "failed", "Failed"
        DELETED = "deleted", "Deleted"  # removed from storage (retention or purge)

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    school = models.ForeignKey(
        "tenancy.School", null=True, blank=True, on_delete=models.PROTECT, related_name="backups"
    )  # empty: the platform database
    database_name = models.CharField(max_length=63)
    kind = models.CharField(max_length=12, choices=Kind.choices, default=Kind.SCHEDULED)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.RUNNING)
    started_at = models.DateTimeField()
    finished_at = models.DateTimeField(null=True, blank=True)
    storage = models.CharField(max_length=10, blank=True)  # "file" or "s3"
    key = models.CharField(max_length=255, blank=True)  # the file's name in storage
    size_bytes = models.BigIntegerField(null=True, blank=True)  # the encrypted file
    database_size_bytes = models.BigIntegerField(null=True, blank=True)
    sha256 = models.CharField(max_length=64, blank=True)
    tables = models.PositiveIntegerField(default=0)
    rows = models.BigIntegerField(default=0)
    release = models.CharField(max_length=40, blank=True)  # the app's schema release then
    summary = models.JSONField(default=dict, blank=True)  # {"tables": {name: rows}, ...}
    error = models.TextField(blank=True)
    verified_at = models.DateTimeField(null=True, blank=True)  # restored by a drill and checked
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-started_at"]
        indexes = [
            models.Index(fields=["school", "status", "-started_at"]),
            models.Index(fields=["kind", "status"]),
        ]

    def __str__(self) -> str:
        return f"{self.database_name} · {self.started_at:%Y-%m-%d %H:%M}"


class Restore(TimeStampedModel):
    class Kind(models.TextChoices):
        RESTORE = "restore", "Restore"
        UNARCHIVE = "unarchive", "Unarchive"
        DRILL = "drill", "Restore drill"

    class Status(models.TextChoices):
        RUNNING = "running", "Running"
        SUCCEEDED = "succeeded", "Succeeded"
        FAILED = "failed", "Failed"
        UNDONE = "undone", "Undone"

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.RESTORE)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.RUNNING)
    school = models.ForeignKey(
        "tenancy.School", null=True, blank=True, on_delete=models.PROTECT, related_name="restores"
    )  # empty: a drill of a platform backup
    backup = models.ForeignKey(Backup, on_delete=models.PROTECT, related_name="restores")
    safety_backup = models.ForeignKey(
        Backup, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    from_database = models.CharField(max_length=63, blank=True)  # the one it replaced
    to_database = models.CharField(max_length=63, blank=True)  # the one it made
    started_at = models.DateTimeField()
    finished_at = models.DateTimeField(null=True, blank=True)
    undo_until = models.DateTimeField(null=True, blank=True)
    cleaned_at = models.DateTimeField(null=True, blank=True)  # the unused database dropped
    log = models.TextField(blank=True)
    error = models.TextField(blank=True)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["-started_at"]

    def __str__(self) -> str:
        target = self.school or "platform"
        return f"{self.get_kind_display()} · {target} · {self.started_at:%Y-%m-%d %H:%M}"

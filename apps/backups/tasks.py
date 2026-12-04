"""Backup jobs. Nightly backups fan out one job per database, so one slow or failing school
doesn't hold up the others, and each is retried on its own."""

import logging

from celery import shared_task
from django.contrib.auth import get_user_model
from django.utils import timezone

from apps.tenancy import statuses
from apps.tenancy.models import School

from . import jobs, storage
from .models import Backup, Restore

logger = logging.getLogger(__name__)
# Not acks_late: Redis hands an unacknowledged job to another worker after an hour, which
# would run a long backup twice. A job lost to a crash is marked failed by housekeeping.
LONG = {"soft_time_limit": 3 * 3600, "time_limit": 3 * 3600 + 300}


def _user(pk):
    return get_user_model().objects.filter(pk=pk).first() if pk else None


@shared_task
def nightly() -> int:
    """Celery beat, 02:00: the platform database, then every school's."""
    if not storage.configured():
        logger.warning("Backups aren't set up (BACKUP_STORAGE / BACKUP_ENCRYPTION_KEY).")
        return 0
    backup_database.delay(None, Backup.Kind.SCHEDULED)
    count = 1
    for pk in jobs.schools_to_back_up().values_list("pk", flat=True):
        backup_database.delay(pk, Backup.Kind.SCHEDULED)
        count += 1
    return count


@shared_task(**LONG)
def backup_database(school_pk: int | None, kind: str, user_pk: int | None = None) -> int | None:
    school = (
        School.objects.select_related("database_server").filter(pk=school_pk).first()
        if school_pk
        else None
    )
    if school_pk and school is None:
        return None
    try:
        backup = jobs.start_backup(school=school, kind=kind, by=_user(user_pk))
    except Exception as error:  # busy, or not set up: nothing to retry
        logger.warning("Backup of %s skipped: %s", school or "platform", error)
        return None
    return jobs.run_backup(backup).pk


@shared_task(**LONG)
def run_backup(backup_pk: int) -> None:
    """A backup the console started (its record already exists)."""
    backup = Backup.objects.select_related("school__database_server").get(pk=backup_pk)
    if backup.status == Backup.Status.RUNNING and backup.finished_at is None:
        jobs.run_backup(backup)


@shared_task(**LONG)
def restore_school(restore_pk: int, safety: bool = True) -> None:
    restore = Restore.objects.select_related("backup", "school").get(pk=restore_pk)
    if restore.status == Restore.Status.RUNNING and restore.finished_at is None:
        jobs.run_restore(restore, safety=safety)


@shared_task(**LONG)
def archive_school(school_pk: int, user_pk: int | None = None) -> None:
    school = School.objects.select_related("database_server").get(pk=school_pk)
    try:
        jobs.archive_school(school, by=_user(user_pk))
    except Exception as error:
        logger.exception("Archiving %s failed", school.slug)
        jobs._notify_failure(f"Archiving {school.name} failed", error, target=school)


@shared_task(**LONG)
def restore_drill() -> int | None:
    """Celery beat, Sundays: restore the least recently checked backup, check it, drop it."""
    if not storage.configured():
        return None
    drill = jobs.drill()
    return drill.pk if drill else None


@shared_task(soft_time_limit=1800, time_limit=1900)
def housekeeping() -> dict:
    """Celery beat, daily: retention, databases left by restores, jobs that died."""
    stale = timezone.now() - jobs.STALE_AFTER
    dead_backups = Backup.objects.filter(status=Backup.Status.RUNNING, started_at__lt=stale)
    dead = dead_backups.update(
        status=Backup.Status.FAILED,
        finished_at=timezone.now(),
        error="The job stopped without finishing (worker restarted?).",
    )
    for restore in Restore.objects.select_related("school").filter(
        status=Restore.Status.RUNNING, started_at__lt=stale
    ):
        restore.status = Restore.Status.FAILED
        restore.error = "The job stopped without finishing (worker restarted?)."
        restore.finished_at = timezone.now()
        restore.save()
        school = restore.school
        if school and school.database_status == statuses.DB_RESTORING:
            # The switch never happened, so the school's own database is untouched.
            school.database_status = statuses.DB_HEALTHY
            school.save(update_fields=["database_status", "updated_at"])
        jobs._notify_failure("A restore stopped without finishing", restore.error, target=school)
    result = {"dead_jobs": dead, "replaced_dropped": jobs.clean_replaced()}
    if storage.configured():
        result["deleted_backups"] = jobs.apply_retention()
    return result


@shared_task(soft_time_limit=3600, time_limit=3700)
def audit_retention() -> int:
    """Celery beat, monthly: audit events older than 7 years go to storage, then away."""
    from apps.tenancy.scope import school_scope

    from .audit_retention import archive_old_events

    if not storage.configured():
        return 0
    moved = archive_old_events(jobs.platform_database())
    for pk in jobs.schools_to_back_up().values_list("pk", flat=True):
        try:
            with school_scope(pk) as school:
                moved += archive_old_events(school.database_name)
        except Exception:
            logger.exception("Audit retention failed for school %s", pk)
    return moved

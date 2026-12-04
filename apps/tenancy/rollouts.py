"""Bringing school databases up to the current schema (screen 09, and every deploy)."""

import logging

from django.utils import timezone

from apps.audit.services import SYSTEM, record_event

from . import databases, schema, statuses
from .models import MigrationResult, MigrationRollout, School

logger = logging.getLogger(__name__)

# Schools whose database exists and is kept up to date.
_MIGRATABLE = {statuses.TRIAL, statuses.ACTIVE, statuses.READ_ONLY, statuses.SUSPENDED}


def migratable_schools():
    return (
        School.objects.filter(status__in=_MIGRATABLE)
        .exclude(database_status__in=[statuses.DB_PENDING, statuses.DB_ARCHIVED])
        .select_related("database_server")
    )


def start(*, schools=None, by=None, label: str = "") -> MigrationRollout:
    rollout = MigrationRollout.objects.create(
        release=schema.current_release(),
        fingerprint=schema.current_fingerprint(),
        started_by=by,
        started_by_label=label,
    )
    targets = list(schools if schools is not None else migratable_schools())
    MigrationResult.objects.bulk_create(
        [
            MigrationResult(rollout=rollout, school=school, from_version=school.schema_version)
            for school in targets
        ]
    )
    return rollout


def migrate_one(result: MigrationResult) -> MigrationResult:
    school = School.objects.select_related("database_server").get(pk=result.school_id)
    if schema.is_up_to_date(school) and school.database_status == statuses.DB_HEALTHY:
        result.status = MigrationResult.Status.SKIPPED
        result.finished_at = timezone.now()
        result.save(update_fields=["status", "finished_at", "updated_at"])
        return result

    School.objects.filter(pk=school.pk).update(database_status=statuses.DB_MIGRATING)
    _touch(school)
    try:
        databases.migrate(school)
    except Exception as error:
        logger.exception("Migration failed for %s", school.database_name)
        result.status = MigrationResult.Status.FAILED
        result.error = str(error)[:4000]
        School.objects.filter(pk=school.pk).update(database_status=statuses.DB_MIGRATION_FAILED)
        record_event(
            "school.migration_failed",
            actor_label=SYSTEM,
            target=school,
            summary=f"{school.database_name}: {str(error)[:200]}",
        )
        _notify(school, error)
    else:
        result.status = MigrationResult.Status.SUCCEEDED
        School.objects.filter(pk=school.pk).update(
            database_status=statuses.DB_HEALTHY,
            schema_version=schema.current_release(),
            schema_fingerprint=schema.current_fingerprint(),
            migrated_at=timezone.now(),
        )
    _touch(school)
    result.finished_at = timezone.now()
    result.save(update_fields=["status", "error", "finished_at", "updated_at"])
    return result


def run(rollout: MigrationRollout, *, only_pending: bool = True) -> MigrationRollout:
    results = rollout.results.select_related("school")
    if only_pending:
        results = results.filter(status=MigrationResult.Status.PENDING)
    for result in results:
        migrate_one(result)
    finish(rollout)
    return rollout


def finish(rollout: MigrationRollout) -> None:
    counts = summary(rollout)
    rollout.status = MigrationRollout.Status.FINISHED
    rollout.finished_at = timezone.now()
    rollout.save(update_fields=["status", "finished_at", "updated_at"])
    record_event(
        "school.migration_rollout",
        actor=rollout.started_by,
        actor_label="" if rollout.started_by else (rollout.started_by_label or SYSTEM),
        target=rollout,
        summary=(
            f"{rollout.release} · {counts['total']} databases · {counts['succeeded']} migrated, "
            f"{counts['skipped']} up to date, {counts['failed']} failed"
        ),
    )


def retry_failed(rollout: MigrationRollout) -> int:
    return rollout.results.filter(status=MigrationResult.Status.FAILED).update(
        status=MigrationResult.Status.PENDING, error="", finished_at=None
    )


def summary(rollout: MigrationRollout) -> dict:
    counts = {status: 0 for status in MigrationResult.Status.values}
    for status in rollout.results.values_list("status", flat=True):
        counts[status] += 1
    done = counts["succeeded"] + counts["skipped"]
    return {"total": sum(counts.values()), "done": done, **counts}


def _touch(school: School) -> None:
    # Clears the cached lookup, so the middleware sees "migrating" / "failed" straight away.
    School.objects.get(pk=school.pk).save(update_fields=["updated_at"])


def _notify(school: School, error: Exception) -> None:
    from django.conf import settings

    from apps.console import roles
    from apps.console.selectors import staff_with_permission
    from apps.notifications import events
    from apps.notifications.services import notify

    notify(
        events.JOB_FAILED,
        recipients=[a.user for a in staff_with_permission(roles.DATABASES_MANAGE)],
        title=f"Migration failed on {school.database_name}",
        body=f"{school.name} · {str(error)[:150]}",
        link="/databases",
        action_label="Retry",
        target=school,
        dedupe_key=f"migration:{school.pk}:{schema.current_fingerprint()}",
        sms_text=f"{settings.PRODUCT_NAME}: migration failed on {school.database_name}.",
    )

"""Backing up, restoring, drilling, archiving and purging, with their records and the
console's alerts. Called by the background jobs (tasks.py) and management commands.

Safety rules:
- One backup or restore at a time per database.
- A restore makes a safety backup of the current database first, loads into a new database,
  checks it, and only then switches the school over. The replaced database is kept for
  RESTORE_UNDO_DAYS, so the restore can be undone.
- A database is only ever dropped if no school uses it.
- Archiving drops a school's database only after its final backup has been restored into a
  scratch database and checked.
"""

import logging
import os
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.audit.services import SYSTEM, record_event
from apps.core.errors import ApiError, Conflict
from apps.tenancy import databases, schema, statuses
from apps.tenancy.models import DatabaseServer, School
from apps.tenancy.naming import check_database_name, restored_name
from apps.tenancy.router import PLATFORM_RESTORE_PREFIX

from . import crypto, engine, retention, storage
from .models import Backup, Restore

logger = logging.getLogger(__name__)
STALE_AFTER = timedelta(hours=6)  # a "running" job older than this is treated as dead


# --- helpers ---------------------------------------------------------------------------------


def platform_database() -> str:
    return settings.DATABASES["default"]["NAME"]


def _server(school: School | None) -> DatabaseServer:
    return school.database_server if school else DatabaseServer.default()


def _key(backup: Backup) -> str:
    when = backup.started_at
    folder = f"schools/{backup.school.slug}" if backup.school_id else "platform"
    return (
        f"{folder}/{when:%Y/%m/%d}/{when:%Y%m%dT%H%M%SZ}-{backup.kind}-"
        f"{backup.public_id.hex[:8]}.kebk"
    )


def _notify_failure(title: str, error: Exception | str, *, target=None, link: str = "") -> None:
    from apps.console import roles
    from apps.console.selectors import staff_with_permission
    from apps.notifications import events
    from apps.notifications.services import notify

    try:
        notify(
            events.JOB_FAILED,
            recipients=[a.user for a in staff_with_permission(roles.DATABASES_MANAGE)],
            title=title,
            body=str(error)[:200],
            link=link or "/databases",
            target=target,
            sms_text=f"{settings.PRODUCT_NAME}: {title}.",
        )
    except Exception:  # an alert failing mustn't hide the original problem
        logger.exception("Couldn't send the alert: %s", title)


def _school_info(school: School | None) -> dict | None:
    if school is None:
        return None
    return {"pk": school.pk, "slug": school.slug, "name": school.name}


def _busy(school: School | None) -> bool:
    since = timezone.now() - STALE_AFTER
    backups = Backup.objects.filter(status=Backup.Status.RUNNING, started_at__gte=since)
    restores = Restore.objects.filter(status=Restore.Status.RUNNING, started_at__gte=since)
    if school is None:
        return backups.filter(school__isnull=True).exists()
    return backups.filter(school=school).exists() or restores.filter(school=school).exists()


def _in_use(name: str) -> bool:
    return name == platform_database() or School.all_objects.filter(database_name=name).exists()


def _drop_unused(server: DatabaseServer, name: str) -> bool:
    """Drop a database we made, unless a school (or the platform) uses it."""
    check_database_name(name)
    if _in_use(name):
        logger.error("Refused to drop %s: it's in use", name)
        return False
    databases.drop_named(server, name)
    return True


# --- backups ---------------------------------------------------------------------------------


def start_backup(
    *, school: School | None = None, kind: str = Backup.Kind.MANUAL, by=None
) -> Backup:
    storage.get_storage()  # fails early (NotConfigured) when backups aren't set up
    if school is not None and school.database_status not in (
        statuses.DB_HEALTHY,
        statuses.DB_MIGRATION_FAILED,
    ):
        raise Conflict(
            f"{school.name}’s database can’t be backed up right now "
            f"({school.get_database_status_display()}).",
            code="database_busy",
        )
    if _busy(school):
        raise Conflict(
            "A backup or restore of this database is already running.", code="backup_running"
        )
    return Backup.objects.create(
        school=school,
        database_name=school.database_name if school else platform_database(),
        kind=kind,
        started_at=timezone.now(),
        storage=settings.BACKUP_STORAGE,
        requested_by=by,
    )


def run_backup(backup: Backup) -> Backup:
    school = backup.school
    target = school.name if school else "the platform database"
    store = storage.get_storage()
    try:
        backup.database_size_bytes = databases.sizes(_server(school), [backup.database_name]).get(
            backup.database_name
        )
        with engine.workdir() as folder:
            made = engine.snapshot(
                _server(school),
                backup.database_name,
                kind=backup.kind,
                school=_school_info(school),
                folder=folder,
            )
            backup.key = _key(backup)
            store.put(backup.key, made.path)
        backup.size_bytes = made.size_bytes
        backup.sha256 = made.sha256
        backup.tables = len(made.tables)
        backup.rows = made.rows
        backup.release = made.manifest["release"]
        backup.summary = {"tables": made.tables, "migrations": made.manifest["migrations"]}
        backup.status = Backup.Status.SUCCEEDED
    except Exception as error:
        logger.exception("Backup of %s failed", backup.database_name)
        backup.status = Backup.Status.FAILED
        backup.error = str(error)[:4000]
        _notify_failure(f"Backup failed for {target}", error, target=school)
    backup.finished_at = timezone.now()
    backup.save()
    return backup


def backup_now(*, school: School | None = None, kind: str = Backup.Kind.MANUAL, by=None) -> Backup:
    return run_backup(start_backup(school=school, kind=kind, by=by))


def latest(school: School | None, *, kinds=None) -> Backup | None:
    found = Backup.objects.filter(status=Backup.Status.SUCCEEDED)
    found = found.filter(school=school) if school else found.filter(school__isnull=True)
    if kinds:
        found = found.filter(kind__in=kinds)
    return found.order_by("-started_at").first()


def schools_to_back_up():
    return School.objects.select_related("database_server").filter(
        status__in=[*statuses.SERVABLE, statuses.SUSPENDED],
        database_status__in=[statuses.DB_HEALTHY, statuses.DB_MIGRATION_FAILED],
    )


# --- fetching --------------------------------------------------------------------------------


def fetch(backup: Backup, folder: str) -> str:
    """Download, check and decrypt a backup; returns the unpacked archive's path."""
    if backup.status != Backup.Status.SUCCEEDED or not backup.key:
        raise engine.RestoreError("That backup can’t be used (it failed or was deleted).")
    sealed = os.path.join(folder, "download.kebk")
    storage.get_storage().get(backup.key, sealed)
    if backup.sha256 and crypto.sha256_file(sealed) != backup.sha256:
        raise engine.RestoreError("The stored backup file doesn’t match its checksum.")
    return engine.unpack(sealed, folder)


def _free_name(school: School, restore: Restore) -> str:
    """tenant_<subdomain>_r<n>, n = this restore's number among the school's restores
    (drills don't count). If that name is taken, the next free one."""
    server = school.database_server
    earlier = Restore.objects.filter(school=school).exclude(kind=Restore.Kind.DRILL)
    number = earlier.exclude(pk=restore.pk).count() + 1
    while True:
        name = restored_name(school.slug, number)
        if not _in_use(name) and not databases.exists_named(server, name):
            return name
        number += 1


def _load_into(server: DatabaseServer, name: str, backup: Backup, *, alias: str, log) -> dict:
    """Create the database, load the backup into it and check it. On failure the new
    database is dropped again."""
    if not databases.create_named(server, name):
        raise engine.RestoreError(f"The database {name} already exists.")
    log(f"Created {name}.")
    databases.register_alias(alias, server, name)
    try:
        with engine.workdir() as folder:
            packed = fetch(backup, folder)
            log("Downloaded and decrypted the backup; the checksum matches.")
            return engine.load(packed, alias, log=log)
    except Exception:
        databases.unregister_alias(alias)
        _drop_unused(server, name)
        raise
    finally:
        databases.unregister_alias(alias)


class _Log:
    def __init__(self, restore: Restore):
        self.restore = restore

    def __call__(self, line: str) -> None:
        stamp = timezone.now().strftime("%H:%M:%S")
        self.restore.log += f"{stamp} {line}\n"
        self.restore.save(update_fields=["log", "updated_at"])


# --- restore ---------------------------------------------------------------------------------


def start_restore(school: School, backup: Backup, *, by=None, safety: bool = True) -> Restore:
    storage.get_storage()
    if backup.school_id != school.pk or backup.status != Backup.Status.SUCCEEDED:
        raise ApiError("Choose a successful backup of this school.", code="invalid_backup")
    if school.status == statuses.ARCHIVED:
        raise Conflict("This school is archived: unarchive it instead.", code="archived")
    if school.database_status not in (statuses.DB_HEALTHY, statuses.DB_MIGRATION_FAILED):
        raise Conflict(
            f"{school.name}’s database is busy ({school.get_database_status_display()}).",
            code="database_busy",
        )
    if _busy(school):
        raise Conflict(
            "A backup or restore of this school is already running.", code="backup_running"
        )
    restore = Restore.objects.create(
        kind=Restore.Kind.RESTORE,
        school=school,
        backup=backup,
        started_at=timezone.now(),
        requested_by=by,
        log="" if safety else "Safety backup skipped (asked for).\n",
    )
    return restore


def run_restore(restore: Restore, *, safety: bool = True) -> Restore:
    school = School.objects.select_related("database_server").get(pk=restore.school_id)
    log = _Log(restore)
    unarchiving = restore.kind == Restore.Kind.UNARCHIVE
    before = school.database_status
    try:
        if not unarchiving:
            school.database_status = statuses.DB_RESTORING
            school.save(update_fields=["database_status", "updated_at"])
            log("The school is in maintenance mode (sign-ins wait) until this finishes.")
            if safety:
                kept = run_backup(
                    Backup.objects.create(
                        school=school,
                        database_name=school.database_name,
                        kind=Backup.Kind.PRE_RESTORE,
                        started_at=timezone.now(),
                        storage=settings.BACKUP_STORAGE,
                        requested_by=restore.requested_by,
                    )
                )
                if kept.status != Backup.Status.SUCCEEDED:
                    raise engine.RestoreError(f"The safety backup failed: {kept.error}")
                restore.safety_backup = kept
                log(f"Safety backup of the current database done ({kept.rows} rows).")
        name = _free_name(school, restore)
        restore.to_database = name
        restore.save(update_fields=["safety_backup", "to_database", "updated_at"])
        _load_into(
            school.database_server,
            name,
            restore.backup,
            alias=f"school_restore_{restore.pk}",
            log=log,
        )
        with transaction.atomic():
            locked = School.objects.select_for_update().get(pk=school.pk)
            restore.from_database = "" if unarchiving else locked.database_name
            locked.database_name = name
            locked.database_status = statuses.DB_HEALTHY
            locked.schema_version = schema.current_release()
            locked.schema_fingerprint = schema.current_fingerprint()
            locked.migrated_at = timezone.now()
            fields = [
                "database_name",
                "database_status",
                "schema_version",
                "schema_fingerprint",
                "migrated_at",
                "updated_at",
            ]
            if unarchiving:
                locked.status = statuses.SUSPENDED
                locked.status_before_suspension = statuses.ACTIVE
                locked.suspended_at = timezone.now()
                locked.suspension_reason = "archived"
                locked.suspension_message = "This school’s account is being reopened."
                fields += [
                    "status",
                    "status_before_suspension",
                    "suspended_at",
                    "suspension_reason",
                    "suspension_message",
                ]
            locked.save(update_fields=fields)
        databases.unregister(school)
        restore.status = Restore.Status.SUCCEEDED
        if not unarchiving:
            restore.undo_until = timezone.now() + timedelta(days=settings.RESTORE_UNDO_DAYS)
        log(f"{school.name} now uses {name}. Everyone signs in again.")
        record_event(
            "backups.unarchived" if unarchiving else "backups.restored",
            actor=restore.requested_by,
            actor_label="" if restore.requested_by else SYSTEM,
            target=school,
            summary=f"{school.database_name}: from the backup of "
            f"{restore.backup.started_at:%d %b %Y %H:%M}",
        )
    except Exception as error:
        logger.exception("Restore of %s failed", school.database_name)
        restore.status = Restore.Status.FAILED
        restore.error = str(error)[:4000]
        log(f"Failed: {error}")
        School.objects.filter(pk=school.pk).update(
            database_status=statuses.DB_ARCHIVED if unarchiving else before
        )
        School.objects.get(pk=school.pk).save(update_fields=["updated_at"])  # clears the cache
        _notify_failure(f"Restore failed for {school.name}", error, target=school)
    restore.finished_at = timezone.now()
    restore.save()
    return restore


def undo(restore: Restore, *, by=None) -> Restore:
    if restore.kind != Restore.Kind.RESTORE or restore.status != Restore.Status.SUCCEEDED:
        raise Conflict("Only a finished restore can be undone.", code="cannot_undo")
    if not restore.undo_until or timezone.now() > restore.undo_until or restore.cleaned_at:
        raise Conflict(
            "The replaced database has been removed; it can’t be undone now.", code="undo_expired"
        )
    school = restore.school
    if school.database_name != restore.to_database:
        raise Conflict(
            "The school has changed database since; undo isn’t possible.", code="cannot_undo"
        )
    if not databases.exists_named(school.database_server, restore.from_database):
        raise Conflict("The replaced database is gone.", code="undo_expired")
    with transaction.atomic():
        locked = School.objects.select_for_update().get(pk=school.pk)
        locked.database_name = restore.from_database
        locked.database_status = statuses.DB_HEALTHY
        locked.save(update_fields=["database_name", "database_status", "updated_at"])
        restore.status = Restore.Status.UNDONE
        restore.save(update_fields=["status", "updated_at"])
    databases.unregister(school)
    record_event(
        "backups.restore_undone",
        actor=by,
        target=school,
        summary=f"Back on {restore.from_database}",
    )
    return restore


# --- drills ----------------------------------------------------------------------------------


def drill(backup: Backup | None = None) -> Restore | None:
    """Restore a backup into a scratch database, check it, drop it. Without a backup, picks
    the school (or platform) whose latest nightly backup was checked longest ago."""
    if backup is None:
        candidates = []
        for school in [None, *schools_to_back_up()]:
            found = latest(school, kinds=[Backup.Kind.SCHEDULED, Backup.Kind.MANUAL])
            if found:
                candidates.append(found)
        if not candidates:
            return None
        backup = min(
            candidates, key=lambda b: (b.verified_at is not None, b.verified_at or b.started_at)
        )
    restore = Restore.objects.create(
        kind=Restore.Kind.DRILL, school=backup.school, backup=backup, started_at=timezone.now()
    )
    log = _Log(restore)
    server = _server(backup.school)
    name = check_database_name(f"tenant_zz_drill_{restore.pk}")
    restore.to_database = name
    alias = (
        f"school_drill_{restore.pk}"
        if backup.school_id
        else f"{PLATFORM_RESTORE_PREFIX}_drill_{restore.pk}"
    )
    try:
        _load_into(server, name, backup, alias=alias, log=log)
        backup.verified_at = timezone.now()
        backup.save(update_fields=["verified_at", "updated_at"])
        restore.status = Restore.Status.SUCCEEDED
        log("Drill passed: the backup restores and checks out.")
    except Exception as error:
        logger.exception("Restore drill of %s failed", backup)
        restore.status = Restore.Status.FAILED
        restore.error = str(error)[:4000]
        log(f"Drill failed: {error}")
        _notify_failure(
            f"Restore drill failed for {backup.database_name}", error, target=backup.school
        )
    finally:
        if databases.exists_named(server, name):
            _drop_unused(server, name)
        restore.cleaned_at = timezone.now()
    restore.finished_at = timezone.now()
    restore.save()
    return restore


# --- archive and purge ------------------------------------------------------------------------


def check_archivable(school: School) -> None:
    if school.status != statuses.SUSPENDED:
        raise Conflict("Suspend the school before archiving it.", code="not_suspended")
    if school.database_status != statuses.DB_HEALTHY:
        raise Conflict("The school’s database must be healthy to archive it.", code="database_busy")
    storage.get_storage()


def archive_school(school: School, *, by=None) -> Backup:
    """Final backup, a drill of it, then the database is dropped."""
    check_archivable(school)
    final = backup_now(school=school, kind=Backup.Kind.ARCHIVE, by=by)
    if final.status != Backup.Status.SUCCEEDED:
        raise engine.RestoreError(f"The final backup failed: {final.error}")
    checked = drill(final)
    if checked is None or checked.status != Restore.Status.SUCCEEDED:
        raise engine.RestoreError("The final backup didn’t pass its check; nothing was removed.")
    old = school.database_name
    school.refresh_from_db()
    school.status = statuses.ARCHIVED
    school.database_status = statuses.DB_ARCHIVED
    school.save(update_fields=["status", "database_status", "updated_at"])
    databases.unregister(school)
    # The school row keeps the name, so _drop_unused would refuse: drop it directly, now
    # that the school is archived and its final backup is verified.
    databases.drop_named(school.database_server, check_database_name(old))
    record_event(
        "backups.archived",
        actor=by,
        actor_label="" if by else SYSTEM,
        target=school,
        summary=f"{old} dropped; final backup {final.key}",
    )
    return final


def start_unarchive(school: School, *, by=None) -> Restore:
    if school.status != statuses.ARCHIVED:
        raise Conflict("Only archived schools can be unarchived.", code="not_archived")
    final = latest(school, kinds=[Backup.Kind.ARCHIVE])
    if final is None:
        raise Conflict("There’s no archive backup for this school.", code="no_backup")
    if _busy(school):
        raise Conflict("A restore of this school is already running.", code="backup_running")
    return Restore.objects.create(
        kind=Restore.Kind.UNARCHIVE,
        school=school,
        backup=final,
        started_at=timezone.now(),
        requested_by=by,
    )


def archived_on(school: School):
    final = latest(school, kinds=[Backup.Kind.ARCHIVE])
    return final.finished_at if final else None


def purge(school: School, *, by=None) -> int:
    """Delete an archived school's backups for good, and the school record (soft)."""
    if school.status != statuses.ARCHIVED:
        raise Conflict("Only archived schools can be purged.", code="not_archived")
    since = archived_on(school)
    wait = timedelta(days=settings.ARCHIVE_PURGE_AFTER_DAYS)
    if since is None or timezone.now() - since < wait:
        raise Conflict(
            f"A school can be purged {settings.ARCHIVE_PURGE_AFTER_DAYS} days after "
            "it was archived.",
            code="too_soon",
        )
    store = storage.get_storage()
    removed = 0
    for backup in Backup.objects.filter(school=school).exclude(status=Backup.Status.DELETED):
        if backup.key:
            store.delete(backup.key)
        backup.status = Backup.Status.DELETED
        backup.deleted_at = timezone.now()
        backup.save(update_fields=["status", "deleted_at", "updated_at"])
        removed += 1
    school.delete(by=by)
    record_event(
        "backups.school_purged",
        actor=by,
        target=school,
        summary=f"{school.name} ({school.slug}): {removed} backups deleted",
    )
    return removed


# --- housekeeping -----------------------------------------------------------------------------


def apply_retention(today=None) -> int:
    today = today or timezone.localdate()
    policy = retention.Policy(
        daily=settings.BACKUP_KEEP_DAILY,
        weekly=settings.BACKUP_KEEP_WEEKLY,
        monthly=settings.BACKUP_KEEP_MONTHLY,
        other_days=settings.BACKUP_KEEP_OTHER_DAYS,
    )
    live = Backup.objects.filter(status=Backup.Status.SUCCEEDED)
    store = storage.get_storage()
    removed = 0
    # A restore's safety backup is kept while the restore can still be undone.
    pinned = set(
        Restore.objects.filter(
            undo_until__gt=timezone.now(), safety_backup__isnull=False
        ).values_list("safety_backup_id", flat=True)
    )
    for school_id in {*live.values_list("school_id", flat=True)}:
        group = list(live.filter(school_id=school_id))
        items = [retention.Item(b.pk, timezone.localtime(b.started_at), b.kind) for b in group]
        doomed = retention.to_delete(items, today=today, policy=policy) - pinned
        for backup in group:
            if backup.pk in doomed:
                store.delete(backup.key)
                backup.status = Backup.Status.DELETED
                backup.deleted_at = timezone.now()
                backup.save(update_fields=["status", "deleted_at", "updated_at"])
                removed += 1
    return removed


def clean_replaced(now=None) -> int:
    """Drop the databases restores left behind once they can no longer be undone."""
    now = now or timezone.now()
    dropped = 0
    due = Restore.objects.select_related("school__database_server").filter(
        kind=Restore.Kind.RESTORE,
        cleaned_at__isnull=True,
        undo_until__lt=now,
        status__in=[Restore.Status.SUCCEEDED, Restore.Status.UNDONE],
    )
    for restore in due:
        name = (
            restore.from_database
            if restore.status == Restore.Status.SUCCEEDED
            else restore.to_database
        )
        if name and _drop_unused(restore.school.database_server, name):
            dropped += 1
        restore.cleaned_at = now
        restore.save(update_fields=["cleaned_at", "updated_at"])
    return dropped

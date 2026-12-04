"""End-to-end: really backs up, restores, drills, archives and drops databases on your
PostgreSQL (like apps/tenancy/tests/test_provisioning_db.py). Needs a database user that may
CREATE DATABASE. Skip with: pytest -m "not tenant_db"
"""

import uuid
from datetime import timedelta

import pytest
from django.db.backends.base.base import BaseDatabaseWrapper
from django.utils import timezone

from apps.academics.models import Subject
from apps.backups import jobs
from apps.backups.models import Backup, Restore
from apps.core.errors import Conflict
from apps.tenancy import databases, statuses
from apps.tenancy.context import use_school_database
from apps.tenancy.models import DatabaseServer, School
from apps.tenancy.naming import database_name_for
from apps.tenancy.router import PLATFORM_RESTORE_PREFIX
from apps.tenancy.tests.test_schools_api import BASE, school_body

pytestmark = [pytest.mark.tenant_db, pytest.mark.django_db(transaction=True)]


@pytest.fixture
def cleanup(transactional_db, monkeypatch, settings, tmp_path):
    """Lets the test connect to the databases it makes (like test_provisioning_db), keeps
    backups in tmp_path, and drops every database the test's schools left behind."""
    guarded = BaseDatabaseWrapper.ensure_connection

    def ensure_connection(self, *args, **kwargs):
        if not self.alias.startswith(("school_", PLATFORM_RESTORE_PREFIX)):
            return guarded(self, *args, **kwargs)
        if self.connection is None:
            with self.wrap_database_errors:
                self.connect()
        return None

    monkeypatch.setattr(BaseDatabaseWrapper, "ensure_connection", ensure_connection)
    settings.BACKUP_STORAGE = "file"
    settings.BACKUP_DIR = str(tmp_path)
    created: list[School] = []
    yield created
    server = DatabaseServer.default()
    for school in created:
        databases.unregister(school)
        base = database_name_for(school.slug)
        with databases.connect(server, autocommit=True) as connection:
            names = [
                row[0]
                for row in connection.execute(
                    "SELECT datname FROM pg_database WHERE datname = %s OR datname LIKE %s",
                    [base, f"{base}\\_r%"],
                ).fetchall()
            ]
        for name in names:
            databases.drop_named(server, name)


def _create(client, cleanup) -> School:
    slug = f"t{uuid.uuid4().hex[:10]}"
    response = client.post(
        f"{BASE}/schools/",
        school_body(slug=slug, draft=False, send_invitation=False),
        format="json",
    )
    assert response.status_code == 201, response.json()
    school = School.objects.select_related("database_server").get(slug=slug)
    cleanup.append(school)
    assert school.database_status == statuses.DB_HEALTHY
    return school


def _in(school: School, action):
    school.refresh_from_db()
    with use_school_database(databases.register(school)):
        return action()


def _subjects(school: School) -> list[str]:
    return _in(school, lambda: sorted(Subject.objects.values_list("name", flat=True)))


def _add(school: School, code: str, name: str) -> None:
    _in(school, lambda: Subject.objects.create(code=code, name=name))


def test_back_up_restore_and_undo(console, cleanup, tmp_path):
    client, _ = console("super_admin")
    school = _create(client, cleanup)
    original = school.database_name
    _add(school, "MTH", "Mathematics")

    backup = jobs.backup_now(school=school)
    assert backup.status == Backup.Status.SUCCEEDED, backup.error
    assert backup.summary["tables"]["academics_subject"] == 1 and backup.tables > 20
    stored = (tmp_path / backup.key).read_bytes()
    assert stored[:4] == b"KEBK" and b"Mathematics" not in stored  # encrypted

    # Something goes wrong after the backup.
    _in(school, lambda: Subject.all_objects.all().delete())
    _add(school, "ENG", "English Language")

    response = client.post(
        f"{BASE}/backups/{backup.public_id}/restore/",
        {"confirm_slug": school.slug},
        format="json",
    )
    assert response.status_code == 202, response.json()
    restore = Restore.objects.get(public_id=response.json()["id"])
    assert restore.status == Restore.Status.SUCCEEDED, restore.log + restore.error
    assert restore.safety_backup.status == Backup.Status.SUCCEEDED
    assert "Checked" in restore.log and "Everyone signs in again" in restore.log
    school.refresh_from_db()
    assert school.database_name == f"{original}_r1"
    assert school.database_status == statuses.DB_HEALTHY
    assert _subjects(school) == ["Mathematics"]
    _add(school, "SCI", "Science")  # ids carry on after the restored ones

    detail = client.get(f"{BASE}/restores/{restore.public_id}/").json()
    assert detail["can_undo"] is True and detail["log"]
    undone = client.post(
        f"{BASE}/restores/{restore.public_id}/undo/",
        {"confirm_slug": school.slug},
        format="json",
    )
    assert undone.status_code == 200 and undone.json()["status"] == "undone"
    school.refresh_from_db()
    assert school.database_name == original
    assert _subjects(school) == ["English Language"]

    # Once the undo window has passed, the database nobody uses any more is dropped.
    assert jobs.clean_replaced(timezone.now() + timedelta(days=8)) == 1
    assert not databases.exists_named(school.database_server, f"{original}_r1")
    assert databases.exists_named(school.database_server, original)

    listed = client.get(f"{BASE}/databases/").json()["databases"]
    row = next(r for r in listed if r["database"] == original)
    assert row["last_backup_at"] is not None and row["size_bytes"] > 0


def test_drill_archive_and_unarchive(console, cleanup):
    client, _ = console("super_admin")
    school = _create(client, cleanup)
    original = school.database_name
    _add(school, "MTH", "Mathematics")
    nightly = jobs.backup_now(school=school, kind=Backup.Kind.SCHEDULED)

    drill = jobs.drill()
    assert drill.status == Restore.Status.SUCCEEDED, drill.log + drill.error
    nightly.refresh_from_db()
    assert nightly.verified_at is not None
    assert not databases.exists_named(school.database_server, drill.to_database)

    school.refresh_from_db()
    with pytest.raises(Conflict):
        jobs.archive_school(school)  # must be suspended first
    school.status = statuses.SUSPENDED
    school.save(update_fields=["status"])
    final = jobs.archive_school(school)
    assert final.kind == Backup.Kind.ARCHIVE
    school.refresh_from_db()
    assert school.status == statuses.ARCHIVED
    assert school.database_status == statuses.DB_ARCHIVED
    assert not databases.exists_named(school.database_server, original)
    with pytest.raises(Conflict):
        jobs.purge(school)  # too soon after archiving

    restore = jobs.run_restore(jobs.start_unarchive(school))
    assert restore.status == Restore.Status.SUCCEEDED, restore.log + restore.error
    school.refresh_from_db()
    assert school.status == statuses.SUSPENDED
    assert school.database_status == statuses.DB_HEALTHY
    assert school.database_name == f"{original}_r1"  # drills don't use up numbers
    assert _subjects(school) == ["Mathematics"]


def test_platform_backup_and_drill(console, cleanup):
    console("developer")  # some platform data
    backup = jobs.backup_now()
    assert backup.status == Backup.Status.SUCCEEDED, backup.error
    assert backup.school is None and "console_staffaccount" in backup.summary["tables"]
    assert "people_student" not in backup.summary["tables"]  # school data isn't here
    drill = jobs.drill(backup)
    assert drill.status == Restore.Status.SUCCEEDED, drill.log + drill.error
    assert not databases.exists_named(DatabaseServer.default(), drill.to_database)


def test_a_failed_restore_leaves_the_school_as_it_was(console, cleanup, monkeypatch):
    client, _ = console("super_admin")
    school = _create(client, cleanup)
    original = school.database_name
    backup = jobs.backup_now(school=school)

    def broken(*args, **kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr("apps.backups.engine.load", broken)
    restore = jobs.run_restore(jobs.start_restore(school, backup, safety=False), safety=False)
    assert restore.status == Restore.Status.FAILED and "disk full" in restore.error
    school.refresh_from_db()
    assert school.database_name == original
    assert school.database_status == statuses.DB_HEALTHY
    assert not databases.exists_named(school.database_server, f"{original}_r1")

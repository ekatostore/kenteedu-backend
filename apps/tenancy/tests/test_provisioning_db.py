"""End-to-end: really creates, migrates and drops school databases on your PostgreSQL.
Needs a database user that may CREATE DATABASE (README §2). Skip with: pytest -m "not tenant_db"
"""

import uuid
from unittest.mock import patch

import pytest
from django.core import mail
from django.core.management import call_command
from django.db.backends.base.base import BaseDatabaseWrapper

from apps.messaging.models import MessageLog
from apps.school.models import SchoolInvitation, SchoolProfile
from apps.tenancy import databases, rollouts, schema, statuses
from apps.tenancy.context import use_school_database
from apps.tenancy.models import MigrationRollout, ProvisioningRun, School

from .test_schools_api import BASE, school_body

pytestmark = [pytest.mark.tenant_db, pytest.mark.django_db(transaction=True)]


@pytest.fixture
def cleanup(transactional_db, monkeypatch):
    """Lets the test connect to school databases, and drops the ones it created.

    Django's test cases (and pytest-django) refuse connections to any database a test
    didn't declare up front, and a school's school_<id> connection only appears while the
    test runs. For those aliases this connects the way Django itself does.
    """
    guarded = BaseDatabaseWrapper.ensure_connection

    def ensure_connection(self, *args, **kwargs):
        if not self.alias.startswith("school_"):
            return guarded(self, *args, **kwargs)
        if self.connection is None:
            with self.wrap_database_errors:
                self.connect()
        return None

    monkeypatch.setattr(BaseDatabaseWrapper, "ensure_connection", ensure_connection)
    created = []
    yield created
    for school in created:
        databases.drop_database(school)


def _create(client, **overrides):
    """With real transactions, the provisioning job runs (eagerly) as the request commits."""
    slug = f"t{uuid.uuid4().hex[:10]}"
    response = client.post(
        f"{BASE}/schools/", school_body(slug=slug, draft=False, **overrides), format="json"
    )
    assert response.status_code == 201, response.json()
    return School.objects.get(slug=slug)


def test_provision_a_school_end_to_end(console, cleanup):
    client, _ = console("developer")
    school = _create(client)
    cleanup.append(school)
    school.refresh_from_db()

    run = ProvisioningRun.objects.get(school=school)
    assert run.status == "succeeded", run.log + run.error
    assert [step["status"] for step in run.steps] == ["done"] * 6
    assert "create database" in run.log and "Applying" in run.log
    assert school.status == statuses.TRIAL
    assert school.database_status == statuses.DB_HEALTHY
    assert schema.is_up_to_date(school)

    alias = databases.register(school)
    assert SchoolProfile.objects.using(alias).get().name == "Tema International School"
    with use_school_database(alias):
        from apps.accounts.models import User

        admin = User.objects.get(email="j.ankrah@temaintl.edu.gh")
        assert not admin.has_usable_password()
        assert SchoolInvitation.objects.get().is_usable()

    [email] = [m for m in mail.outbox if "is ready" in m.subject]
    assert f"https://{school.slug}.example.test/accept-invitation?token=" in email.body
    assert (
        "token"
        not in MessageLog.objects.get(purpose="school.admin_invitation", channel="email").body
    )

    progress = client.get(f"{BASE}/schools/{school.public_id}/provisioning/").json()
    assert progress["progress"] == 100
    assert progress["summary"]["sign_in_address"] == f"{school.slug}.example.test"


def test_a_failed_step_is_retried_from_where_it_stopped(console, cleanup):
    client, _ = console("developer")
    with patch(
        "apps.tenancy.databases.migrate", side_effect=databases.DatabaseError("lock timeout")
    ):
        school = _create(client, send_invitation=False)
    cleanup.append(school)
    school.refresh_from_db()
    assert school.status == statuses.FAILED
    failed = ProvisioningRun.objects.get(school=school)
    assert [s["status"] for s in failed.steps[:2]] == ["done", "failed"]

    response = client.post(f"{BASE}/schools/{school.public_id}/provision/")
    assert response.status_code == 202
    retry = ProvisioningRun.objects.filter(school=school).first()
    assert retry.status == "succeeded", retry.log + retry.error
    assert "create database" not in retry.log  # the database step wasn't repeated
    assert retry.steps[-1]["status"] == "skipped"  # no invitation requested


def test_migrate_schools_command(console, cleanup):
    client, _ = console("developer")
    school = _create(client, send_invitation=False)
    cleanup.append(school)

    call_command("migrate_schools")
    assert rollouts.summary(MigrationRollout.objects.first())["skipped"] == 1  # up to date

    School.objects.filter(pk=school.pk).update(schema_fingerprint="old")
    call_command("migrate_schools")
    school.refresh_from_db()
    assert school.schema_fingerprint == schema.current_fingerprint()
    assert rollouts.summary(MigrationRollout.objects.first())["succeeded"] == 1

    screen = client.get(f"{BASE}/databases/").json()
    [row] = screen["databases"]
    assert row["database"] == school.database_name and row["up_to_date"] is True


def test_a_failed_migration_is_shown_and_retried(console, cleanup):
    client, _ = console("developer")
    school = _create(client, send_invitation=False)
    cleanup.append(school)
    School.objects.filter(pk=school.pk).update(schema_fingerprint="old")

    with patch("apps.tenancy.databases.migrate", side_effect=databases.DatabaseError("boom")):
        started = client.post(f"{BASE}/databases/rollouts/")
    assert started.status_code == 202
    latest = client.get(f"{BASE}/databases/rollouts/latest/").json()
    assert latest["failed"] == 1 and latest["failures"][0]["error"] == "boom"
    school.refresh_from_db()
    assert school.database_status == statuses.DB_MIGRATION_FAILED

    retried = client.post(f"{BASE}/databases/rollouts/{latest['id']}/retry-failed/")
    assert retried.status_code == 202
    school.refresh_from_db()
    assert school.database_status == statuses.DB_HEALTHY
    assert client.get(f"{BASE}/databases/rollouts/latest/").json()["succeeded"] == 1

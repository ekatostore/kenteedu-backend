"""Console backup endpoints: permissions, confirmations and guard rails (no real backups;
those are in test_backups_db.py)."""

import uuid

import pytest
from django.utils import timezone

from apps.backups.models import Backup
from apps.tenancy.models import School
from apps.tenancy.tests.test_schools_api import BASE, school_body

pytestmark = pytest.mark.django_db


@pytest.fixture
def draft_school(console):
    client, _ = console("super_admin")
    slug = f"t{uuid.uuid4().hex[:10]}"
    response = client.post(f"{BASE}/schools/", school_body(slug=slug, draft=True), format="json")
    assert response.status_code == 201, response.json()
    return School.objects.get(slug=slug)


@pytest.fixture
def backup(draft_school):
    return Backup.objects.create(
        school=draft_school,
        database_name=draft_school.database_name,
        kind="manual",
        status="succeeded",
        started_at=timezone.now(),
        storage="file",
        key="schools/x/a.kebk",
    )


def test_status_and_database_list(console, draft_school):
    client, _ = console("developer")
    body = client.get(f"{BASE}/backups/status/").json()
    assert body["configured"] is True and body["storage"].startswith("Folder")
    listed = client.get(f"{BASE}/databases/").json()
    assert listed["backups_configured"] is True
    assert client.get(f"{BASE}/backups/").json()["count"] == 0
    assert console("support")[0].get(f"{BASE}/backups/").status_code == 403


def test_backups_not_set_up(console, draft_school, settings):
    settings.BACKUP_STORAGE = ""
    client, _ = console("developer")
    response = client.post(f"{BASE}/backups/", {"platform": True}, format="json")
    assert response.status_code == 400 and response.json()["code"] == "backups_not_configured"
    status = client.get(f"{BASE}/backups/status/").json()
    assert status["configured"] is False and "point-in-time" in status["storage"]


def test_backup_now_needs_a_healthy_database(console, draft_school):
    client, _ = console("developer")
    chosen = client.post(f"{BASE}/backups/", {"school": str(draft_school.public_id)}, format="json")
    assert chosen.status_code == 409 and chosen.json()["code"] == "database_busy"
    both = client.post(f"{BASE}/backups/", {"platform": True, "all": True}, format="json")
    assert both.status_code == 400


def test_restoring_is_for_super_admins_who_confirm(console, backup, draft_school):
    developer, _ = console("developer")
    url = f"{BASE}/backups/{backup.public_id}/restore/"
    refused = developer.post(url, {"confirm_slug": draft_school.slug}, format="json")
    assert refused.status_code == 403
    admin, _ = console("super_admin")
    wrong = admin.post(url, {"confirm_slug": "not-it"}, format="json")
    assert wrong.status_code == 400 and wrong.json()["code"] == "confirmation_mismatch"
    busy = admin.post(url, {"confirm_slug": draft_school.slug}, format="json")
    assert busy.status_code == 409 and busy.json()["code"] == "database_busy"  # no database yet


def test_archive_and_purge_guard_rails(console, draft_school):
    admin, _ = console("super_admin")
    school_url = f"{BASE}/schools/{draft_school.public_id}"
    body = {"confirm_slug": draft_school.slug}
    archive = admin.post(f"{school_url}/archive/", body, format="json")
    assert archive.status_code == 409 and archive.json()["code"] == "not_suspended"
    purge = admin.post(f"{school_url}/purge/", body, format="json")
    assert purge.status_code == 409 and purge.json()["code"] == "not_archived"
    unarchive = admin.post(f"{school_url}/unarchive/", body, format="json")
    assert unarchive.status_code == 409 and unarchive.json()["code"] == "not_archived"
    developer, _ = console("developer")
    assert developer.post(f"{school_url}/archive/", body, format="json").status_code == 403

import csv
import io

import pytest
from django.test import RequestFactory

from apps.audit.models import AuditEvent
from apps.audit.services import record_event

BASE = "/api/v1/console/audit-log"
pytestmark = pytest.mark.django_db


def _event(action="staff.role_changed", **kwargs):
    request = RequestFactory().get("/", REMOTE_ADDR="41.66.12.7")
    return record_event(action, request=request, **kwargs)


def test_ips_are_masked_except_for_super_admins(console):
    _event(summary="Efua Mensah: Support → Developer")
    dev_client, _ = console("developer")
    row = dev_client.get(f"{BASE}/").json()["results"][0]
    assert row["ip"] == "41.66.x.x"
    assert row["action_label"] == "Changed role" and row["category"] == "team"

    admin_client, _ = console("super_admin")
    row = admin_client.get(f"{BASE}/", {"q": "Efua"}).json()["results"][0]
    assert row["ip"] == "41.66.12.7"


def test_filters(console, make_staff):
    client, _ = console("super_admin")
    person = make_staff("developer", name="Kwame Nkansah")
    _event("staff.signed_in", actor=person.user)
    _event("onboarding_request.team_notified", actor_label="System", summary="In-app to 3 people")

    by_person = client.get(f"{BASE}/", {"who": str(person.public_id)}).json()["results"]
    assert {r["action"] for r in by_person} == {"staff.signed_in"}
    system = client.get(f"{BASE}/", {"who": "system"}).json()["results"]
    assert "onboarding_request.team_notified" in {r["action"] for r in system}
    sign_ins = client.get(f"{BASE}/", {"category": "sign_in"}).json()["results"]
    assert {r["category"] for r in sign_ins} == {"sign_in"}
    assert client.get(f"{BASE}/", {"category": "nonsense"}).status_code == 400
    assert client.get(f"{BASE}/", {"since": "26/11/2026"}).status_code == 400


def test_support_cannot_read_the_audit_log(console):
    client, _ = console("support")
    assert client.get(f"{BASE}/").status_code == 403


def test_export(console):
    client, _ = console("super_admin")
    _event(summary="=cmd|' /C calc'!A0")
    response = client.get(f"{BASE}/export/")
    text = b"".join(response.streaming_content).decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(text)))
    assert rows[0] == ["When", "Who", "Action", "Target", "Details", "IP"]
    assert any(row[4].startswith("'=cmd") for row in rows[1:])
    assert AuditEvent.objects.filter(action="audit_log.exported").exists()
    dev_client, _ = console("developer")
    assert dev_client.get(f"{BASE}/export/").status_code == 403  # view, but not export


def test_overview(console, api_client, join_payload):
    client, _ = console("support")
    api_client.post("/api/v1/onboarding/requests/", join_payload(), format="json")
    body = client.get("/api/v1/console/overview/").json()
    assert body["onboarding"]["new"] == 1
    assert body["recent_activity"] == []  # support can't read the audit log
    admin_client, _ = console("super_admin")
    assert admin_client.get("/api/v1/console/overview/").json()["recent_activity"]

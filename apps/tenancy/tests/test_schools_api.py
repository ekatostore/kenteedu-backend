import json

import pytest
from django.test import Client

from apps.audit.models import AuditEvent
from apps.tenancy import statuses
from apps.tenancy.models import DatabaseServer, Plan, School

BASE = "/api/v1/console"
pytestmark = pytest.mark.django_db


def school_body(**overrides):
    body = {
        "name": "Tema International School",
        "school_type": "basic-jhs",
        "region": "Greater Accra",
        "city": "Comm. 18, Tema",
        "official_email": "Office@TemaIntl.edu.gh",
        "phone": "030 221 4455",
        "slug": "temaintl2",
        "admin": {
            "full_name": "Josephine Ankrah",
            "email": "J.Ankrah@temaintl.edu.gh",
            "phone": "024 400 1122",
        },
        "send_invitation": True,
        "subscription": {
            "plan": "term",
            "estimated_students": 650,
            "trial_days": 14,
            "discount": "none",
        },
        "seed_defaults": True,
        "allowed_modules": ["transport", "fees", "fees"],
        "draft": True,
    }
    body.update(overrides)
    return body


def make_school(slug="northbridge", status=statuses.ACTIVE, db_status=statuses.DB_HEALTHY, **kw):
    Plan.ensure_defaults()
    values = {
        "name": kw.pop("name", "Northbridge Academy"),
        "slug": slug,
        "official_email": "office@northbridge.test",
        "phone": "+233302000000",
        "admin_name": "Ama Owusu",
        "admin_email": "ama@northbridge.test",
        "database_name": f"tenant_{slug.replace('-', '_')}",
        "database_server": DatabaseServer.default(),
        "status": status,
        "database_status": db_status,
        "city": "East Legon",
        "region": "Greater Accra",
    }
    values.update(kw)
    return School.objects.create(**values)


def test_create_a_draft_school(console):
    client, _ = console("developer")
    response = client.post(f"{BASE}/schools/", school_body(), format="json")
    assert response.status_code == 201, response.json()
    body = response.json()
    assert body["status"] == "draft" and body["provisioning"] is None
    assert body["tenant_id"].startswith("tn_")
    assert body["database"]["name"] == "tenant_temaintl2"
    assert body["allowed_modules"] == ["fees", "transport"]  # deduplicated, in module order
    assert body["subscription"]["first_invoice"]["total"] == 16_250
    assert body["subscription"]["trial_ends_on"]
    school = School.objects.get()
    assert school.official_email == "office@temaintl.edu.gh"
    assert school.phone == "+233302214455" and school.admin_phone == "+233244001122"
    assert AuditEvent.objects.filter(action="school.created").exists()


def test_subdomain_rules(console):
    client, _ = console("developer")
    make_school(slug="northbridge")
    taken = client.get(f"{BASE}/schools/check-subdomain/", {"slug": "northbridge"}).json()
    assert taken["available"] is False and "already uses" in taken["reason"]
    reserved = client.get(f"{BASE}/schools/check-subdomain/", {"slug": "admin"}).json()
    assert reserved["available"] is False
    free = client.get(f"{BASE}/schools/check-subdomain/", {"slug": "kasoaheights"}).json()
    assert free == {
        "slug": "kasoaheights",
        "available": True,
        "reason": None,
        "address": "kasoaheights.example.test",
        "database_name": "tenant_kasoaheights",
    }
    response = client.post(f"{BASE}/schools/", school_body(slug="northbridge"), format="json")
    assert response.status_code == 400 and "slug" in response.json()


def test_support_can_look_but_not_create(console):
    client, _ = console("support")
    assert client.get(f"{BASE}/schools/").status_code == 200
    assert client.post(f"{BASE}/schools/", school_body(), format="json").status_code == 403


def test_list_and_filters(console):
    client, _ = console("support")
    make_school(slug="northbridge")
    make_school(slug="seaview", name="Takoradi Seaview Academy", status=statuses.SUSPENDED)
    body = client.get(f"{BASE}/schools/").json()
    assert body["count"] == 2 and body["counts"]["suspended"] == 1
    suspended = client.get(f"{BASE}/schools/", {"status": "suspended"}).json()["results"]
    assert [s["slug"] for s in suspended] == ["seaview"]
    assert client.get(f"{BASE}/schools/", {"q": "takoradi"}).json()["count"] == 1


def test_form_options(console):
    client, _ = console("developer")
    body = client.get(f"{BASE}/schools/options/").json()
    assert [p["code"] for p in body["plans"]] == ["term", "yearly"]
    assert body["trial_days"] == [0, 14, 30]
    assert body["servers"][0]["name"] == "primary"


def test_suspend_and_reactivate(console, django_capture_on_commit_callbacks):
    from django.core import mail

    client, _ = console("developer")
    school = make_school(db_status=statuses.DB_PENDING)  # no database, so no sessions to end
    url = f"{BASE}/schools/{school.public_id}"

    wrong = client.post(
        f"{url}/suspend/", {"reason": "unpaid", "confirm_slug": "nope"}, format="json"
    )
    assert wrong.json()["code"] == "confirmation_mismatch"

    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(
            f"{url}/suspend/",
            {
                "reason": "unpaid",
                "message": "Please pay invoice KE-2026-0315.",
                "confirm_slug": "Northbridge",
                "notify": True,
            },
            format="json",
        )
    assert response.status_code == 200, response.json()
    assert response.json()["status"] == "suspended"
    assert response.json()["suspension"]["message"] == "Please pay invoice KE-2026-0315."
    [email] = mail.outbox
    assert sorted(email.to) == ["ama@northbridge.test", "office@northbridge.test"]
    assert "No data has been deleted" in email.body

    back = client.post(f"{url}/reactivate/")
    assert back.json()["status"] == "active"


def test_school_draft_from_a_join_request(console, api_client, join_payload):
    client, _ = console("developer")
    api_client.post("/api/v1/onboarding/requests/", join_payload(), format="json")
    from apps.onboarding.models import OnboardingRequest

    request_obj = OnboardingRequest.objects.get()
    draft = client.get(f"{BASE}/onboarding/requests/{request_obj.public_id}/school-draft/").json()
    assert draft["name"] == "Northbridge International School"
    assert draft["slug"] == "northbridge"
    assert draft["admin"]["email"] == request_obj.contact_email
    assert draft["subscription"]["estimated_students"] == 350


# --- public lookup --------------------------------------------------------------------------


def test_lookup_by_address_and_by_name(api_client):
    make_school(slug="northbridge")
    make_school(slug="kumasiroyal", name="Kumasi Royal College", city="Kumasi", region="Ashanti")
    make_school(slug="hidden", name="Hidden School", status=statuses.SUSPENDED)

    by_slug = api_client.get("/api/v1/schools/lookup/", {"slug": "northbridge"}).json()
    assert by_slug == {
        "results": [
            {
                "slug": "northbridge",
                "name": "Northbridge Academy",
                "town": "East Legon",
                "region": "Greater Accra",
            }
        ]
    }
    assert (
        api_client.get("/api/v1/schools/lookup/", {"q": "kumasi royal"}).json()["results"][0][
            "slug"
        ]
        == "kumasiroyal"
    )
    assert api_client.get("/api/v1/schools/lookup/", {"q": "hidden"}).json()["results"] == []
    assert api_client.get("/api/v1/schools/lookup/", {"q": "a"}).status_code == 400


# --- the middleware -------------------------------------------------------------------------


def _get(host, path="/api/health/", method="get"):
    return getattr(Client(), method)(path, HTTP_HOST=host)


@pytest.mark.parametrize(
    ("status", "db_status", "code", "http"),
    [
        (statuses.SUSPENDED, statuses.DB_HEALTHY, "school_suspended", 403),
        (statuses.PROVISIONING, statuses.DB_PENDING, "school_setting_up", 503),
        (statuses.ACTIVE, statuses.DB_MIGRATION_FAILED, "school_updating", 503),
        (statuses.DRAFT, statuses.DB_PENDING, "school_not_found", 404),
    ],
)
def test_schools_that_cannot_be_used(status, db_status, code, http):
    make_school(
        slug="northbridge",
        status=status,
        db_status=db_status,
        suspension_message="Unpaid since October.",
    )
    response = _get("northbridge.example.test")
    assert response.status_code == http
    assert json.loads(response.content)["code"] == code


def test_suspension_message_is_shown():
    make_school(status=statuses.SUSPENDED, suspension_message="Call us on 030 000 0000.")
    assert json.loads(_get("northbridge.example.test").content)["detail"] == (
        "Call us on 030 000 0000."
    )


def test_read_only_schools_refuse_changes():
    make_school(status=statuses.READ_ONLY)
    assert _get("northbridge.example.test").status_code == 200  # reading works
    response = _get("northbridge.example.test", "/api/v1/contact/messages/", method="post")
    assert response.status_code == 403
    assert json.loads(response.content)["code"] == "school_read_only"


def test_lookup_cache_is_cleared_when_the_school_changes():
    school = make_school(status=statuses.ACTIVE)
    assert _get("northbridge.example.test").status_code == 200
    school.status = statuses.SUSPENDED
    school.save()
    assert _get("northbridge.example.test").status_code == 403


def test_the_console_is_not_served_on_school_addresses(console):
    make_school()
    client, _ = console("developer")
    response = client.get(f"{BASE}/auth/me/", HTTP_HOST="northbridge.example.test")
    assert response.status_code == 404

import pytest
from django.utils import timezone

from apps.billing.tests.conftest import ConsoleClient, billing_console  # noqa: F401
from apps.messaging.models import MessageLog
from apps.messaging.sms import memory
from apps.notifications import events
from apps.notifications.models import Notification
from apps.tenancy import sender_ids
from apps.tenancy.context import use_platform_database
from apps.tenancy.models import SenderId

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])

API = "/api/v1/settings/integrations/sms-sender/"
CONSOLE = "/api/v1/console/sender-ids/"


@pytest.fixture(autouse=True)
def _platform_sender(settings):
    settings.ARKESEL_SENDER_ID = "KENTEEDU"


@pytest.fixture
def admin_account(member):
    return member("school_admin", name="Ama Owusu", phone="+233244000111")


@pytest.fixture
def admin(admin_account, sign_in):
    return sign_in(admin_account)


@pytest.fixture
def team(billing_console):  # noqa: F811
    client, _ = billing_console("super_admin")
    return client


def _other_school(name="Akwaaba Academy", slug="akwaaba"):
    from apps.tenancy import statuses
    from apps.tenancy.models import DatabaseServer, School

    with use_platform_database():
        return School.objects.create(
            name=name,
            slug=slug,
            official_email=f"office@{slug}.test",
            phone="+233302000001",
            admin_name="Kofi Boateng",
            admin_email=f"k.boateng@{slug}.test",
            database_name=f"tenant_{slug}",
            database_server=DatabaseServer.default(),
            status=statuses.ACTIVE,
            database_status=statuses.DB_HEALTHY,
        )


@pytest.fixture
def test_sms(school, admin, admin_account, sms_outbox):
    from django.core.cache import cache
    from django.db.models import Value
    from django.db.models.functions import Concat

    def send():
        cache.delete(f"integrations:test-sms:{school.pk}:{admin_account.pk}")
        MessageLog.objects.filter(purpose="integrations.test_sms").update(
            idempotency_key=Concat("idempotency_key", Value(":done"))
        )
        response = admin.post(
            "/api/v1/settings/integrations/test-sms/", {"phone": "024 123 4567"}, format="json"
        )
        assert response.status_code == 202, response.json()
        return sms_outbox[-1]

    return send


@pytest.mark.parametrize(
    ("name", "ok"),
    [
        ("AKWAABA SCH", True),
        ("Nbridge", True),
        ("AB", False),
        ("NORTHBRIDGE A", False),
        ("NB-ACADEMY", False),
        ("2026", False),
        ("MTN", False),
        ("Kente Edu", False),
        ("PO LICE", False),
    ],
)
def test_what_a_sender_id_may_be(name, ok):
    assert (sender_ids.problem(sender_ids.tidy(name)) is None) is ok


def test_a_name_is_suggested_from_the_schools():
    assert sender_ids.suggest("Akwaaba Demo School") == "AKWAABA SCH"
    assert sender_ids.suggest("Northbridge Academy") == "NORTHBRIDGE"
    assert sender_ids.suggest("St. Mary's International School") == "ST MARYS"
    assert sender_ids.suggest("The Presbyterian Boys' Senior High School") == "PRESBY BOYS"
    assert sender_ids.tidy("  Akwaaba   SCH ") == "Akwaaba SCH"


def test_ask_approve_and_texts_go_out_under_the_schools_name(admin, admin_account, team, test_sms):
    start = admin.get(API).json()
    assert start["in_use"] == "KENTEEDU" and start["own"] is None
    assert start["suggestion"] == "NORTHBRIDGE"

    asked = admin.post(
        API, {"name": " Nbridge  Sch ", "purpose": "Fees and absence alerts"}, format="json"
    )
    assert asked.status_code == 201, asked.json()
    request = asked.json()["request"]
    assert request["name"] == "Nbridge Sch" and request["status"] == "pending"
    assert asked.json()["in_use"] == "KENTEEDU"
    with use_platform_database():
        assert Notification.objects.filter(event=events.SENDER_ID_REQUEST).exists()
    again = admin.post(API, {"name": "NBRIDGE"}, format="json")
    assert again.status_code == 409 and again.json()["code"] == "request_pending"
    assert test_sms().sender == "KENTEEDU"

    waiting = team.get(CONSOLE).json()
    assert [r["name"] for r in waiting["results"]] == ["Nbridge Sch"]
    assert waiting["counts"]["pending"] == 1
    assert team.get(f"{CONSOLE}summary/").json()["counts"]["pending"] == 1
    approved = team.post(f"{CONSOLE}{request['id']}/approve/")
    assert approved.status_code == 200, approved.json()
    assert approved.json()["status"] == "approved"

    notice = Notification.objects.get(recipient=admin_account.user, event=events.SENDER_ID_CHANGED)
    assert notice.title == "Your SMS sender ID Nbridge Sch is approved"
    assert admin.get(API).json()["in_use"] == "Nbridge Sch"
    assert admin.get("/api/v1/settings/integrations/").json()["sms"]["sender_id"] == "Nbridge Sch"
    sent = test_sms()
    assert sent.sender == "Nbridge Sch"
    assert MessageLog.objects.filter(purpose="integrations.test_sms").latest(
        "created_at"
    ).sender == ("Nbridge Sch")
    twice = team.post(f"{CONSOLE}{request['id']}/approve/")
    assert twice.status_code == 409

    admin.post(API, {"name": "NORTHBRIDGE"}, format="json")
    assert test_sms().sender == "Nbridge Sch"
    new = admin.get(API).json()["request"]
    team.post(f"{CONSOLE}{new['id']}/approve/")
    assert test_sms().sender == "NORTHBRIDGE"
    with use_platform_database():
        statuses = dict(SenderId.objects.values_list("name", "status"))
    assert statuses == {"Nbridge Sch": "replaced", "NORTHBRIDGE": "approved"}

    assert admin.delete(f"{API}current/").status_code == 200
    assert admin.get(API).json()["in_use"] == "KENTEEDU"
    assert test_sms().sender == "KENTEEDU"


def test_a_name_that_isnt_approved_says_why(school, admin, admin_account, team):
    admin.post(API, {"name": "NBRIDGE"}, format="json")
    request = admin.get(API).json()["request"]
    no_reason = team.post(f"{CONSOLE}{request['id']}/reject/", {"note": ""}, format="json")
    assert no_reason.status_code == 400
    team.post(
        f"{CONSOLE}{request['id']}/reject/",
        {"note": "MTN wants the school's full name in it."},
        format="json",
    )
    view = admin.get(API).json()
    assert view["request"] is None
    assert view["declined"]["note"] == "MTN wants the school's full name in it."
    notice = Notification.objects.get(recipient=admin_account.user, event=events.SENDER_ID_CHANGED)
    assert "full name" in notice.body
    admin.post(API, {"name": "NORTHBRIDGE"}, format="json")
    assert admin.get(API).json()["declined"] is None


def test_a_request_can_be_withdrawn(school, admin):
    admin.post(API, {"name": "NBRIDGE"}, format="json")
    withdrawn = admin.delete(f"{API}request/")
    assert withdrawn.status_code == 200 and withdrawn.json()["request"] is None
    assert admin.delete(f"{API}request/").status_code == 409


def test_names_another_school_holds_or_that_are_reserved_are_refused(school, admin):
    other = _other_school()
    with use_platform_database():
        SenderId.objects.create(school=other, name="AKWAABA", key="AKWAABA")
    taken = admin.post(API, {"name": "Akwaaba"}, format="json")
    assert taken.status_code == 400
    assert "Another school" in taken.json()["name"][0]
    reserved = admin.post(API, {"name": "MTN"}, format="json")
    assert reserved.status_code == 400 and "reserved" in reserved.json()["name"][0]


def test_only_a_school_admin_asks(school, member, sign_in):
    accountant = sign_in(member("accountant"))
    assert accountant.post(API, {"name": "NBRIDGE"}).status_code == 403


def test_a_refused_name_is_paused_and_the_text_still_goes(admin, admin_account, team, test_sms):
    admin.post(API, {"name": "NBRIDGE"}, format="json")
    team.post(f"{CONSOLE}{admin.get(API).json()['request']['id']}/approve/")
    memory.refused_senders.add("NBRIDGE")

    sent = test_sms()
    assert sent.sender == "KENTEEDU"
    log = MessageLog.objects.filter(purpose="integrations.test_sms").latest("created_at")
    assert log.status == "sent" and log.sender == "KENTEEDU"
    view = admin.get(API).json()
    assert view["own"]["paused"] is True and view["in_use"] == "KENTEEDU"
    notice = Notification.objects.filter(
        recipient=admin_account.user, event=events.SENDER_ID_CHANGED
    ).latest("created_at")
    assert notice.title == "Your SMS sender ID NBRIDGE is paused"
    paused = team.get(CONSOLE, {"status": "paused"}).json()["results"]
    assert [r["name"] for r in paused] == ["NBRIDGE"] and "refused" in paused[0]["pause_reason"]
    assert test_sms().sender == "KENTEEDU"

    memory.refused_senders.clear()
    resumed = team.post(f"{CONSOLE}{paused[0]['id']}/resume/")
    assert resumed.status_code == 200 and resumed.json()["paused"] is False
    assert test_sms().sender == "NBRIDGE"


def test_platform_messages_keep_the_platform_name(school, sms_outbox):
    from apps.messaging.services import send_sms

    other = _other_school()
    with use_platform_database():
        SenderId.objects.create(
            school=other,
            name="AKWAABA",
            key="AKWAABA",
            status=SenderId.Status.APPROVED,
            decided_at=timezone.now(),
        )
        send_sms(
            to=["+233244000123"],
            message="Your invoice is ready",
            purpose="billing.invoice",
            idempotency_key="invoice:1:sms",
        )
    assert sms_outbox[-1].sender == "KENTEEDU"
    assert sender_ids.sender_for(other.pk) == "AKWAABA"

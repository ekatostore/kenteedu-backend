import pytest
from django.core import mail

from apps.notifications import events
from apps.notifications.models import Notification
from apps.notifications.services import EmailSpec, notify

BASE = "/api/v1/console/notifications"
pytestmark = pytest.mark.django_db


def _notify(users, *, key="REQ-1", **kwargs):
    return notify(
        events.NEW_ONBOARDING_REQUEST,
        recipients=users,
        title="New onboarding request · Accra Grace Academy",
        body="Kwabena Asiedu (Head teacher)",
        link="/onboarding/requests/x",
        action_label="View request",
        dedupe_key=key,
        **kwargs,
    )


def test_list_unread_and_mark_read(console):
    client, staff = console("support")
    _notify([staff.user], key="A")
    _notify([staff.user], key="B")

    body = client.get(f"{BASE}/").json()
    assert body["count"] == 2 and body["unread_count"] == 2
    assert body["unread_by_category"]["onboarding"] == 2
    first = body["results"][0]
    assert first["action_label"] == "View request" and first["is_read"] is False

    assert client.post(f"{BASE}/{first['id']}/read/").json()["is_read"] is True
    assert client.get(f"{BASE}/", {"filter": "unread"}).json()["count"] == 1
    assert client.post(f"{BASE}/read-all/").json()["marked_read"] == 1
    assert client.get(f"{BASE}/").json()["unread_count"] == 0


def test_people_only_see_their_own(console, make_staff):
    client, _ = console("support")
    other = make_staff("support")
    _notify([other.user])
    assert client.get(f"{BASE}/").json()["count"] == 0
    notification = Notification.objects.get()
    assert client.post(f"{BASE}/{notification.public_id}/read/").status_code == 404


def test_the_same_event_reaches_each_person_once(make_staff):
    staff = make_staff("support")
    _notify([staff.user])
    _notify([staff.user])
    assert Notification.objects.count() == 1


def test_preferences_change_delivery(console, django_capture_on_commit_callbacks):
    client, staff = console("support", phone="+233244000001")
    defaults = {p["event"]: p for p in client.get(f"{BASE}/preferences/").json()["preferences"]}
    assert defaults[events.NEW_ONBOARDING_REQUEST] | {"label": ""} == {
        "event": events.NEW_ONBOARDING_REQUEST,
        "label": "",
        "in_app": True,
        "email": True,
        "sms": False,
    }

    response = client.put(
        f"{BASE}/preferences/",
        {
            "preferences": [
                {
                    "event": events.NEW_ONBOARDING_REQUEST,
                    "in_app": True,
                    "email": False,
                    "sms": True,
                }
            ]
        },
        format="json",
    )
    assert response.status_code == 200

    from apps.messaging.sms import memory

    with django_capture_on_commit_callbacks(execute=True):
        delivery = _notify(
            [staff.user],
            email=EmailSpec(
                template="onboarding_team_alert",
                context_builder="apps.onboarding.tasks.team_alert_context",
                builder_kwargs={"pk": 0},
            ),
            sms_text="New join request",
        )
    assert (delivery.in_app, delivery.email, delivery.sms) == (1, 0, 1)
    assert mail.outbox == []
    assert memory.outbox[0].recipients == ["+233244000001"]


def test_onboarding_audience_is_listed(console, make_staff):
    client, _ = console("super_admin")
    make_staff("support", name="Efua Mensah")
    make_staff("billing", name="Akwasi Boadi")
    audience = client.get(f"{BASE}/preferences/").json()["onboarding_audience"]
    names = {person["full_name"] for person in audience["people"]}
    assert "Efua Mensah" in names and "Akwasi Boadi" not in names
    assert audience["also_email"] == ["team@example.test"]
    assert audience["can_edit_also_email"] is True


def test_delivery_summary_wording():
    from apps.notifications.services import Delivery

    assert Delivery(in_app=3, email=2).describe() == "In-app to 3 people · email to 2"
    assert Delivery(in_app=1, sms=1).describe() == "In-app to 1 person · SMS to 1"

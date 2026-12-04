"""Phone notifications (Web Push, P1): turning push on for a device, the fourth channel in
the notification settings, sending through notify(), and cleaning up."""

import base64

import pytest
from django.core.cache import cache
from django.test import TestCase

from apps.access.models import DeviceSession
from apps.communication.models import PushSubscription
from apps.communication.services import notify, push
from apps.notifications import events

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])

KEY = push.generate_private_key()
ENDPOINT = "https://fcm.googleapis.com/fcm/send/abc123"


def _browser_keys():
    """A real-looking p256dh (65 bytes) and auth (16 bytes), as the browser sends them."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    point = (
        ec.generate_private_key(ec.SECP256R1())
        .public_key()
        .public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    )
    encode = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()  # noqa: E731
    return {"p256dh": encode(point), "auth": encode(b"0123456789abcdef")}


@pytest.fixture
def push_on(settings):
    settings.WEB_PUSH_PRIVATE_KEY = KEY
    settings.WEB_PUSH_CONTACT = "mailto:support@kenteedu.test"
    cache.clear()


@pytest.fixture
def sent(monkeypatch):
    """Every push handed to the push service: (endpoint, data, urgency)."""
    calls = []

    def fake(subscription, data, *, urgency):
        calls.append((subscription.endpoint, data, urgency))

    monkeypatch.setattr(push, "_webpush", fake)
    return calls


def _subscribe(client, endpoint=ENDPOINT):
    return client.post(
        "/api/v1/notifications/push/",
        {"endpoint": endpoint, "keys": _browser_keys()},
        format="json",
    )


def test_push_is_off_until_the_key_is_set(school, member, sign_in, settings):
    settings.WEB_PUSH_PRIVATE_KEY = ""
    client = sign_in(member("teacher", name="Kojo Mensah"))
    assert client.get("/api/v1/notifications/push/").json()["available"] is False
    assert _subscribe(client).json()["code"] == "push_off"


def test_a_device_turns_push_on_and_gets_notifications(school, member, sign_in, push_on, sent):
    teacher = member("teacher", name="Kojo Mensah")
    client = sign_in(teacher)
    info = client.get("/api/v1/notifications/push/").json()
    assert info["available"] is True and len(push._unb64url(info["public_key"])) == 65

    response = _subscribe(client)
    assert response.status_code == 201, response.json()
    assert response.json()["this_device"] is True
    saved = PushSubscription.objects.get()
    assert saved.account == teacher and saved.device.user == teacher.user

    with TestCase.captureOnCommitCallbacks(using=ALIAS, execute=True):
        delivery = notify.notify(
            school,
            events.STAFF_JOINED,
            accounts=[teacher],
            title="Comfort Addo joined",
            body="She signed in for the first time.",
            link="/staff",
        )
    assert delivery.push == 1
    assert len(sent) == 1
    endpoint, data, urgency = sent[0]
    assert endpoint == ENDPOINT and urgency == "normal"
    assert data["title"] == "Comfort Addo joined" and data["link"] == "/staff"
    assert data["school"] == school.name


def test_push_is_a_fourth_channel_in_my_settings(school, member, sign_in, push_on, sent):
    teacher = member("teacher", name="Kojo Mensah")
    client = sign_in(teacher)
    _subscribe(client)
    rows = {
        p["event"]: p for p in client.get("/api/v1/notifications/preferences/").json()["results"]
    }
    assert rows[events.STAFF_JOINED]["push"] is True  # follows in-app by default

    saved = client.put(
        "/api/v1/notifications/preferences/",
        {
            "preferences": [
                {
                    "event": events.STAFF_JOINED,
                    "in_app": True,
                    "sms": False,
                    "email": False,
                    "push": False,
                }
            ]
        },
        format="json",
    ).json()
    assert {p["event"]: p for p in saved["results"]}[events.STAFF_JOINED]["push"] is False
    with TestCase.captureOnCommitCallbacks(using=ALIAS, execute=True):
        delivery = notify.notify(school, events.STAFF_JOINED, accounts=[teacher], title="Hi")
    assert delivery.in_app == 1 and delivery.push == 0 and sent == []

    # An older app that doesn't send "push" keeps the saved choice.
    client.put(
        "/api/v1/notifications/preferences/",
        {
            "preferences": [
                {"event": events.STAFF_JOINED, "in_app": True, "sms": False, "email": True}
            ]
        },
        format="json",
    )
    assert notify.channels_for(teacher.user, events.STAFF_JOINED).push is False


def test_only_real_push_services_are_accepted(school, member, sign_in, push_on):
    client = sign_in(member("teacher", name="Kojo Mensah"))
    for bad in (
        "http://fcm.googleapis.com/fcm/send/x",  # not https
        "https://evil.example.com/fcm.googleapis.com",
        "https://fcm.googleapis.com.evil.example/x",
        "https://169.254.169.254/latest/meta-data",
    ):
        assert _subscribe(client, bad).json()["code"] == "push_endpoint", bad
    assert push.allowed_endpoint("https://web.push.apple.com/QGz")
    assert push.allowed_endpoint("https://wns2-db5p.notify.windows.com/w/?token=x")
    assert push.allowed_endpoint("https://updates.push.services.mozilla.com/wpush/v2/x")
    assert PushSubscription.objects.count() == 0


def test_signing_out_stops_push_to_that_phone(school, member, sign_in, push_on, sent):
    teacher = member("teacher", name="Kojo Mensah")
    client = sign_in(teacher)
    _subscribe(client)
    client.post("/api/v1/auth/sign-out/")
    assert PushSubscription.objects.count() == 0

    # The next person on the same phone takes the subscription over.
    other = member("teacher", name="Abena Owusu")
    second = sign_in(other)
    assert _subscribe(second).status_code == 201
    assert PushSubscription.objects.get().account == other


def test_gone_subscriptions_are_removed(school, member, sign_in, push_on, monkeypatch):
    teacher = member("teacher", name="Kojo Mensah")
    _subscribe(sign_in(teacher))
    _subscribe(sign_in(teacher), "https://updates.push.services.mozilla.com/wpush/v2/two")

    def fake(subscription, data, *, urgency):
        if "mozilla" in subscription.endpoint:
            raise push.Gone
        raise ConnectionError("push service down")

    monkeypatch.setattr(push, "_webpush", fake)
    assert push.deliver(teacher.pk, {"title": "x"}) == 0
    left = PushSubscription.objects.get()
    assert left.endpoint == ENDPOINT and left.failures == 1
    for _ in range(4):
        push.deliver(teacher.pk, {"title": "x"})
    assert PushSubscription.objects.count() == 0


def test_expired_sign_ins_get_no_push(school, member, sign_in, push_on, sent):
    from datetime import timedelta

    from django.utils import timezone

    teacher = member("teacher", name="Kojo Mensah")
    _subscribe(sign_in(teacher))
    DeviceSession.objects.update(expires_at=timezone.now() - timedelta(minutes=1))
    assert push.deliver(teacher.pk, {"title": "x"}) == 0 and sent == []


def test_each_push_goes_once_and_tests_are_limited(school, member, sign_in, push_on, sent):
    from apps.communication.tasks import send_push

    teacher = member("teacher", name="Kojo Mensah")
    client = sign_in(teacher)
    _subscribe(client)
    send_push(school.pk, [teacher.pk], {"title": "x"}, "same-key")
    send_push(school.pk, [teacher.pk], {"title": "x"}, "same-key")
    assert len(sent) == 1

    for _ in range(3):
        assert client.post("/api/v1/notifications/push/test/").status_code == 202
    assert client.post("/api/v1/notifications/push/test/").json()["code"] == "too_many_tests"
    assert sent[-1][1]["kind"] == "test"


def test_turning_push_off_on_this_device(school, member, sign_in, push_on):
    client = sign_in(member("teacher", name="Kojo Mensah"))
    _subscribe(client)
    response = client.delete(
        "/api/v1/notifications/push/", {"endpoint": ENDPOINT}, format="json"
    ).json()
    assert response["devices"] == 0 and PushSubscription.objects.count() == 0


def test_payloads_stay_small(school):
    data = push.payload(school, title="T" * 500, body="B" * 5000, link="https://evil.example")
    assert len(data["title"]) == 120 and len(data["body"]) <= 300
    assert data["link"] == ""  # only paths inside the app
    for elsewhere in ("//evil.example/x", "/\\evil.example", "javascript:alert(1)"):
        assert push.payload(school, title="T", link=elsewhere)["link"] == ""
    assert push.payload(school, title="T", link="/fees?tab=1")["link"] == "/fees?tab=1"

import pytest
from django.core import mail

from apps.access.models import DeviceSession, SchoolAccount
from apps.audit.models import AuditEvent

from .conftest import ALIAS, PASSWORD, SchoolClient, last_code

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])

SIGN_IN = "/api/v1/auth/sign-in/"


def _post(client, url, body):
    return client.post(url, body, format="json")


def test_only_on_school_addresses(school):
    from rest_framework.test import APIClient

    assert APIClient().post(SIGN_IN, {}, format="json").status_code == 404
    brand = SchoolClient().get("/api/v1/auth/school/").json()
    assert brand == {
        "name": "Northbridge Academy",
        "slug": "northbridge",
        "initial": "N",
        "address": "northbridge.example.test",
        "read_only": False,
        "logo_url": None,
        "motto": "",
        "colours": None,
    }
    # The platform admin site isn't served on a school's address.
    assert SchoolClient().get("/admin/").status_code == 404


def test_sign_in_with_email_or_phone(member, client_):
    teacher = member("teacher", email="k.mensah@northbridge.edu.gh", phone="+233244100200")
    response = _post(
        client_, SIGN_IN, {"identifier": "K.Mensah@Northbridge.edu.gh ", "password": PASSWORD}
    )
    body = response.json()
    assert response.status_code == 200, body
    assert body["status"] == "signed_in" and body["redirect_to"] == "/dashboard"
    assert body["account"]["role"]["key"] == "teacher"
    assert "library" in body["account"]["permissions"]  # turned on for this school
    assert "transport" not in body["account"]["permissions"]  # turned off
    assert client_.get("/api/v1/me/").json()["id"] == str(teacher.public_id)
    assert DeviceSession.objects.filter(user=teacher.user).count() == 1

    by_phone = SchoolClient()
    assert (
        _post(by_phone, SIGN_IN, {"identifier": "024 410 0200", "password": PASSWORD}).json()[
            "status"
        ]
        == "signed_in"
    )
    assert AuditEvent.objects.filter(action="access.signed_in").count() == 2


@pytest.mark.parametrize("identifier", ["nobody@northbridge.edu.gh", "person1@northbridge.edu.gh"])
def test_wrong_details_get_one_answer(member, client_, identifier):
    member("teacher")  # person1@...
    response = _post(client_, SIGN_IN, {"identifier": identifier, "password": "wrong-password"})
    assert response.status_code == 401
    assert response.json()["code"] == "invalid_credentials"


def test_locked_after_five_failures(member, client_):
    teacher = member("teacher")
    for _ in range(5):
        _post(client_, SIGN_IN, {"identifier": teacher.user.email, "password": "nope"})
    response = _post(client_, SIGN_IN, {"identifier": teacher.user.email, "password": PASSWORD})
    assert response.status_code == 429
    assert response.json()["code"] == "too_many_attempts"
    assert "15 minutes" in response.json()["detail"]


def test_unknown_addresses_lock_the_same_way(school, client_):
    for _ in range(5):
        _post(client_, SIGN_IN, {"identifier": "ghost@northbridge.edu.gh", "password": "nope"})
    response = _post(client_, SIGN_IN, {"identifier": "ghost@northbridge.edu.gh", "password": "x"})
    assert response.status_code == 429


def test_suspended_and_invited_accounts(member, client_):
    suspended = member("teacher", status="suspended")
    response = _post(client_, SIGN_IN, {"identifier": suspended.user.email, "password": PASSWORD})
    assert response.status_code == 403 and response.json()["code"] == "account_suspended"
    invited = member("teacher", status="invited")
    response = _post(client_, SIGN_IN, {"identifier": invited.user.email, "password": PASSWORD})
    assert response.status_code == 401


def test_two_step_by_sms(member, client_, sms_outbox):
    admin = member("school_admin", phone="+233243301020")
    response = _post(
        client_, SIGN_IN, {"identifier": admin.user.email, "password": PASSWORD, "remember": True}
    )
    body = response.json()
    assert body["status"] == "two_step_required"
    assert body["method"] == "sms" and body["sent_to"] == "024 ••• ••20"
    assert body["expires_in_seconds"] == 300
    assert client_.get("/api/v1/me/").status_code == 403  # not signed in yet

    assert (
        _post(client_, "/api/v1/auth/two-step/verify/", {"code": "000000"}).json()["code"]
        == "invalid_code"
    )
    response = _post(
        client_,
        "/api/v1/auth/two-step/verify/",
        {"code": last_code(sms_outbox), "trust_device": True},
    )
    assert response.json()["status"] == "signed_in"
    assert "school_trusted_device" in response.cookies
    admin.refresh_from_db()
    assert admin.two_step_method == "sms"  # required by the role, now confirmed
    assert client_.get("/api/v1/me/").json()["two_step"]["enabled"] is True

    # The trusted browser skips the code next time.
    again = SchoolClient()
    again.cookies["school_trusted_device"] = response.cookies["school_trusted_device"].value
    assert (
        _post(again, SIGN_IN, {"identifier": admin.user.email, "password": PASSWORD}).json()[
            "status"
        ]
        == "signed_in"
    )


def test_two_step_codes_work_once(member, client_, sms_outbox):
    admin = member("school_admin", phone="+233243301020")
    _post(client_, SIGN_IN, {"identifier": admin.user.email, "password": PASSWORD})
    code = last_code(sms_outbox)
    assert _post(client_, "/api/v1/auth/two-step/verify/", {"code": code}).status_code == 200
    other = SchoolClient()
    _post(other, SIGN_IN, {"identifier": admin.user.email, "password": PASSWORD})
    # Within 30 s no new code is sent; the first one was already used.
    assert _post(other, "/api/v1/auth/two-step/verify/", {"code": code}).status_code == 400


def test_two_step_with_an_authenticator_app(member, client_):
    from django.utils import timezone

    from apps.console import totp

    admin = member("school_admin", two_step="totp")
    secret = totp.new_secret()
    SchoolAccount.objects.filter(pk=admin.pk).update(
        totp_secret=secret, totp_confirmed_at=timezone.now()
    )
    body = _post(client_, SIGN_IN, {"identifier": admin.user.email, "password": PASSWORD}).json()
    assert body["method"] == "totp" and "sent_to" not in body
    import time

    code = totp.code_at_step(secret, totp.step_at(time.time()))
    response = _post(client_, "/api/v1/auth/two-step/verify/", {"code": code, "method": "totp"})
    assert response.json()["status"] == "signed_in"


def test_admin_without_phone_signs_in_and_must_set_up(member, client_):
    admin = member("school_admin")  # email only
    body = _post(client_, SIGN_IN, {"identifier": admin.user.email, "password": PASSWORD}).json()
    assert body["status"] == "signed_in"
    assert body["account"]["two_step"]["setup_required"] is True


def test_sign_in_with_an_sms_code(member, client_, sms_outbox):
    parent = member("parent", phone="+233244102209", email=None)
    response = _post(client_, "/api/v1/auth/code/request/", {"phone": "024 410 2209"})
    assert response.status_code == 202 and response.json()["sent_to"] == "024 ••• ••09"
    assert "Northbridge Academy: your sign-in code" in sms_outbox[-1].message
    response = _post(
        client_,
        "/api/v1/auth/code/verify/",
        {"phone": "0244102209", "code": last_code(sms_outbox)},
    )
    assert response.json()["status"] == "signed_in"
    assert response.json()["account"]["role"]["data_scope"] == "own_children"
    assert parent.user.email is None
    from apps.messaging.models import MessageLog

    assert last_code(sms_outbox) not in MessageLog.objects.get(channel="sms").body


def test_sms_codes_dont_reveal_who_has_an_account(school, client_, sms_outbox):
    response = _post(client_, "/api/v1/auth/code/request/", {"phone": "024 999 9999"})
    assert response.status_code == 202 and response.json()["sent_to"] == "024 ••• ••99"
    assert sms_outbox == []
    # …and the same 30-second wait applies.
    again = _post(client_, "/api/v1/auth/code/request/", {"phone": "024 999 9999"})
    assert again.status_code == 429


def test_code_sign_in_isnt_for_two_step_accounts(member, client_, sms_outbox):
    member("school_admin", phone="+233243301020")
    _post(client_, "/api/v1/auth/code/request/", {"phone": "0243301020"})
    response = _post(
        client_, "/api/v1/auth/code/verify/", {"phone": "0243301020", "code": last_code(sms_outbox)}
    )
    assert response.status_code == 403 and response.json()["code"] == "password_required"


def test_sign_out_and_ended_sessions(member, sign_in):
    teacher = member("teacher")
    client = sign_in(teacher)
    assert client.post("/api/v1/auth/sign-out/").status_code == 204
    assert client.get("/api/v1/me/").status_code == 403

    client = sign_in(teacher)
    SchoolAccount.objects.filter(pk=teacher.pk).update(credentials_version=99)
    response = client.get("/api/v1/me/")
    assert response.status_code == 403 and response.json()["code"] == "session_ended"


def test_sessions_belong_to_one_school(member, sign_in):
    """A session for this school isn't valid on the platform's own address."""
    client = sign_in(member("teacher"))
    from rest_framework.test import APIClient

    other = APIClient()
    other.cookies = client.cookies
    assert other.get("/api/v1/me/").status_code == 404
    assert mail.outbox == []


def test_signing_in_again_on_a_signed_in_browser(member, client_):
    """A second sign-in on the same browser (another tab, or a session brought back by a
    restored backup) starts a fresh session instead of failing on the old one's key."""
    teacher = member("teacher", email="k.mensah@northbridge.edu.gh")
    body = {"identifier": "k.mensah@northbridge.edu.gh", "password": PASSWORD}
    assert _post(client_, SIGN_IN, body).json()["status"] == "signed_in"
    first = DeviceSession.objects.get(user=teacher.user).session_key

    again = _post(client_, SIGN_IN, body)
    assert again.status_code == 200, again.json()
    assert again.json()["status"] == "signed_in"
    [device] = DeviceSession.objects.filter(user=teacher.user)
    assert device.session_key != first
    assert client_.get("/api/v1/me/").status_code == 200

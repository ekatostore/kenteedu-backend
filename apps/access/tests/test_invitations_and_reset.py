import re

import pytest
from django.core import mail

from apps.access.models import SchoolAccount
from apps.messaging.models import MessageLog

from .conftest import ALIAS, PASSWORD, SchoolClient, last_code

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])

NEW_PASSWORD = "Akwaaba!2026-term"


def _token(text: str, path: str) -> str:
    return re.search(rf"{path}\?token=([\w-]+)", text).group(1)


def _invite(client, **body):
    payload = {
        "full_name": "Comfort Addo",
        "identifier": "c.addo@northbridge.edu.gh",
        "role": "teacher",
        **body,
    }
    return client.post("/api/v1/settings/users/invitations/", payload, format="json")


@pytest.fixture
def admin_client(member, sign_in):
    admin = member("school_admin", email="a.owusu@northbridge.edu.gh")
    return sign_in(admin)


def test_invite_and_accept(admin_client, sms_outbox):
    response = _invite(admin_client, phone="020 118 4432")
    assert response.status_code == 201, response.json()
    assert response.json()["status"] == "invited"
    [email] = mail.outbox
    assert email.to == ["c.addo@northbridge.edu.gh"]
    assert "invited you to sign in to Northbridge Academy as Teacher" in email.body
    token = _token(email.body, "accept-invitation")
    assert "invited you to sign in as Teacher" in sms_outbox[-1].message
    assert token not in MessageLog.objects.get(channel="email").body  # never kept

    visitor = SchoolClient()
    opened = visitor.post(
        "/api/v1/auth/invitation/inspect/", {"token": token}, format="json"
    ).json()
    assert opened["full_name"] == "Comfort Addo"
    assert opened["role"] == {"key": "teacher", "name": "Teacher"}
    assert opened["school"]["sign_in_address"] == "northbridge.example.test"
    assert opened["school"]["plan"]["label"] == "Term plan"

    weak = visitor.post(
        "/api/v1/auth/invitation/accept/",
        {
            "token": token,
            "full_name": "Comfort Addo",
            "password": "short",
            "confirm_password": "short",
            "accept_terms": True,
        },
        format="json",
    )
    assert weak.status_code == 400 and weak.json()["code"] == "weak_password"
    assert "new_password" in weak.json()

    accepted = visitor.post(
        "/api/v1/auth/invitation/accept/",
        {
            "token": token,
            "full_name": "Comfort A. Addo",
            "password": NEW_PASSWORD,
            "confirm_password": NEW_PASSWORD,
            "accept_terms": True,
        },
        format="json",
    )
    assert accepted.status_code == 201, accepted.json()
    assert accepted.json()["status"] == "signed_in"
    assert accepted.json()["redirect_to"] == "/dashboard"
    account = SchoolAccount.objects.get(user__email="c.addo@northbridge.edu.gh")
    assert account.status == "active" and account.user.full_name == "Comfort A. Addo"
    assert account.terms_accepted_at is not None
    assert visitor.get("/api/v1/me/").status_code == 200

    again = SchoolClient().post("/api/v1/auth/invitation/inspect/", {"token": token}, format="json")
    assert again.json()["code"] == "invalid_invitation"


def test_terms_must_be_accepted(admin_client):
    _invite(admin_client)
    token = _token(mail.outbox[-1].body, "accept-invitation")
    response = SchoolClient().post(
        "/api/v1/auth/invitation/accept/",
        {
            "token": token,
            "full_name": "Comfort Addo",
            "password": NEW_PASSWORD,
            "confirm_password": NEW_PASSWORD,
            "accept_terms": False,
        },
        format="json",
    )
    assert response.json()["code"] == "terms_required"


def test_phone_only_invitation_by_sms(admin_client, sms_outbox):
    response = _invite(
        admin_client, full_name="Ebo Quansah", identifier="020 118 4432", role="parent"
    )
    assert response.status_code == 201
    assert response.json()["contact"] == "020 118 4432"
    assert mail.outbox == []
    assert "/accept-invitation?token=" in sms_outbox[-1].message


def test_resend_replaces_the_link(admin_client):
    account_id = _invite(admin_client).json()["id"]
    first = _token(mail.outbox[-1].body, "accept-invitation")
    response = admin_client.post(f"/api/v1/settings/users/{account_id}/resend-invitation/")
    assert response.status_code == 200
    second = _token(mail.outbox[-1].body, "accept-invitation")
    visitor = SchoolClient()
    assert (
        visitor.post(
            "/api/v1/auth/invitation/inspect/", {"token": first}, format="json"
        ).status_code
        == 400
    )
    assert (
        visitor.post(
            "/api/v1/auth/invitation/inspect/", {"token": second}, format="json"
        ).status_code
        == 200
    )


def test_cant_invite_someone_twice(admin_client):
    _invite(admin_client)
    response = _invite(admin_client)
    assert response.status_code == 409 and response.json()["code"] == "already_has_account"


def test_only_super_admins_invite_super_admins(admin_client):
    response = _invite(admin_client, role="super_admin")
    assert response.status_code == 403


def test_bulk_invitations_report_each_row(admin_client):
    response = admin_client.post(
        "/api/v1/settings/users/invitations/bulk/",
        {
            "role": "teacher",
            "rows": [
                {"full_name": "Kojo Mensah", "identifier": "k.mensah@northbridge.edu.gh"},
                {"full_name": "Grace Boateng", "identifier": "024 410 2209", "role": "Parent"},
                {"full_name": "Nobody", "identifier": "not an address"},
            ],
        },
        format="json",
    )
    body = response.json()
    assert response.status_code == 201
    assert body["invited"] == 2 and body["failed"] == 1
    assert body["results"][2]["ok"] is False
    grace = SchoolAccount.objects.get(user__phone="+233244102209")
    assert grace.role.key == "parent"


def test_the_first_admin_from_provisioning_can_accept(school):
    """Phase 3 invitations (made while setting the school up) still work."""
    from apps.access.services import invitations
    from apps.core.tokens import hash_token
    from apps.school.models import SchoolInvitation

    SchoolInvitation.objects.create(
        email="a.owusu@northbridge.edu.gh",
        full_name="Ama Owusu",
        role="school_admin",
        token_hash=hash_token("first-admin-token"),
    )
    invitation = invitations.find("first-admin-token")
    assert invitations.summary(school, invitation)["two_step_required"] is True
    response = SchoolClient().post(
        "/api/v1/auth/invitation/accept/",
        {
            "token": "first-admin-token",
            "full_name": "Ama Owusu",
            "password": NEW_PASSWORD,
            "confirm_password": NEW_PASSWORD,
            "accept_terms": True,
            "enable_two_step": True,
        },
        format="json",
    )
    assert response.status_code == 201, response.json()
    assert response.json()["redirect_to"] == "/setup"
    assert SchoolAccount.objects.get().role.key == "school_admin"


# --- password reset ---------------------------------------------------------------------------


def test_reset_by_email_link(member):
    teacher = member("teacher", email="k.mensah@northbridge.edu.gh")
    visitor = SchoolClient()
    response = visitor.post(
        "/api/v1/auth/password-reset/",
        {"identifier": "k.mensah@northbridge.edu.gh", "channel": "email"},
        format="json",
    )
    assert response.status_code == 202
    token = _token(mail.outbox[-1].body, "reset-password")
    assert (
        visitor.post(
            "/api/v1/auth/password-reset/inspect/", {"token": token}, format="json"
        ).json()["account"]
        == "k.mensah@northbridge.edu.gh"
    )

    check = visitor.post(
        "/api/v1/auth/password-reset/check/", {"token": token, "password": PASSWORD}, format="json"
    ).json()
    assert {r["key"]: r["met"] for r in check["rules"]}["not_reused"] is False

    reused = visitor.post(
        "/api/v1/auth/password-reset/complete/",
        {"token": token, "new_password": PASSWORD, "confirm_password": PASSWORD},
        format="json",
    )
    assert reused.json()["code"] == "weak_password"

    done = visitor.post(
        "/api/v1/auth/password-reset/complete/",
        {"token": token, "new_password": NEW_PASSWORD, "confirm_password": NEW_PASSWORD},
        format="json",
    )
    assert done.status_code == 200 and done.json()["redirect_to"] == "/sign-in"
    teacher.user.refresh_from_db()
    assert teacher.user.check_password(NEW_PASSWORD)
    assert "was changed" in mail.outbox[-1].subject
    assert (
        visitor.post(
            "/api/v1/auth/password-reset/complete/",
            {
                "token": token,
                "new_password": "Another!pass99",
                "confirm_password": "Another!pass99",
            },
            format="json",
        ).json()["code"]
        == "invalid_reset_link"
    )


def test_reset_by_sms_code(member, sms_outbox):
    member("parent", email=None, phone="+233244102209")
    visitor = SchoolClient()
    response = visitor.post(
        "/api/v1/auth/password-reset/",
        {"identifier": "024 410 2209", "channel": "sms"},
        format="json",
    )
    assert response.json()["sent_to"] == "024 ••• ••09"
    token = visitor.post(
        "/api/v1/auth/password-reset/verify-code/",
        {"phone": "0244102209", "code": last_code(sms_outbox)},
        format="json",
    ).json()["token"]
    done = visitor.post(
        "/api/v1/auth/password-reset/complete/",
        {"token": token, "new_password": NEW_PASSWORD, "confirm_password": NEW_PASSWORD},
        format="json",
    )
    assert done.status_code == 200


def test_reset_doesnt_reveal_accounts(school, sms_outbox):
    visitor = SchoolClient()
    for channel in ("email", "sms"):
        response = visitor.post(
            "/api/v1/auth/password-reset/",
            {"identifier": "ghost@northbridge.edu.gh", "channel": channel},
            format="json",
        )
        assert response.status_code == 202
    assert mail.outbox == [] and sms_outbox == []


def test_reset_ends_every_session(member, sign_in):
    teacher = member("teacher")
    signed_in = sign_in(teacher)
    SchoolClient().post(
        "/api/v1/auth/password-reset/", {"identifier": teacher.user.email}, format="json"
    )
    token = _token(mail.outbox[-1].body, "reset-password")
    SchoolClient().post(
        "/api/v1/auth/password-reset/complete/",
        {"token": token, "new_password": NEW_PASSWORD, "confirm_password": NEW_PASSWORD},
        format="json",
    )
    assert signed_in.get("/api/v1/me/").status_code == 403

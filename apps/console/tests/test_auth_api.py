import pytest
from django.core import mail
from rest_framework.test import APIClient

from apps.audit.models import AuditEvent
from apps.console.models import StaffAccount
from apps.console.testing import console_login, current_code

BASE = "/api/v1/console"
pytestmark = pytest.mark.django_db


def sign_in(client, account, *, code=None, password="a-long-password-123"):
    return client.post(
        f"{BASE}/auth/sign-in/",
        {
            "email": account.user.email.upper(),  # emails are case-insensitive
            "password": password,
            "code": code if code is not None else current_code(account.totp_secret),
        },
        format="json",
    )


def test_sign_in_with_password_and_code(make_staff):
    account = make_staff("developer")
    client = APIClient()

    response = sign_in(client, account)

    assert response.status_code == 200, response.json()
    body = response.json()
    assert body["staff"]["role"] == "developer"
    assert "onboarding.manage" in body["staff"]["permissions"]
    assert body["csrf_token"]
    assert client.get(f"{BASE}/auth/me/").json()["email"] == account.user.email
    assert AuditEvent.objects.filter(action="staff.signed_in").count() == 1


@pytest.mark.parametrize("wrong", ["password", "code"])
def test_wrong_password_or_code_gives_the_same_answer(make_staff, wrong):
    account = make_staff()
    kwargs = {"password": "nope-nope-nope"} if wrong == "password" else {"code": "000000"}
    response = sign_in(APIClient(), account, **kwargs)
    assert response.status_code == 400
    assert response.json()["code"] == "invalid_credentials"
    account.refresh_from_db()
    assert account.failed_sign_ins == 1


def test_unknown_email(make_staff):
    response = APIClient().post(
        f"{BASE}/auth/sign-in/",
        {"email": "nobody@kenteedu.test", "password": "whatever-123", "code": "123456"},
        format="json",
    )
    assert response.status_code == 400
    assert response.json()["code"] == "invalid_credentials"


def test_a_code_works_only_once(make_staff):
    account = make_staff()
    code = current_code(account.totp_secret)
    assert sign_in(APIClient(), account, code=code).status_code == 200
    assert sign_in(APIClient(), account, code=code).status_code == 400


def test_lockout_after_five_failures(make_staff):
    account = make_staff()
    client = APIClient()
    statuses = [sign_in(client, account, code="000000").status_code for _ in range(5)]
    assert statuses == [400, 400, 400, 400, 403]

    response = sign_in(client, account)  # even the right code is refused while locked
    assert response.status_code == 403
    assert response.json()["code"] == "account_locked"
    assert response.json()["retry_after_seconds"] > 0
    assert AuditEvent.objects.filter(action="staff.locked_out").count() == 1


def test_people_without_two_step_cannot_sign_in(make_staff):
    account = make_staff(two_step=False)
    response = sign_in(APIClient(), account, code="123456")
    assert response.status_code == 400


def test_school_users_cannot_use_the_console(db):
    from apps.accounts.models import User

    User.objects.create_user("head@school.test", "a-long-password-123", full_name="Head")
    response = APIClient().post(
        f"{BASE}/auth/sign-in/",
        {"email": "head@school.test", "password": "a-long-password-123", "code": "123456"},
        format="json",
    )
    assert response.status_code == 400


def test_signed_out_callers_are_refused(db):
    response = APIClient().get(f"{BASE}/auth/me/")
    assert response.status_code == 403
    assert response.json()["code"] == "not_authenticated"


def test_deactivation_ends_existing_sessions(console, make_staff):
    admin_client, _ = console("super_admin")
    member_client, member = console("support")
    assert member_client.get(f"{BASE}/auth/me/").status_code == 200

    response = admin_client.post(f"{BASE}/team/{member.public_id}/deactivate/")
    assert response.status_code == 200

    response = member_client.get(f"{BASE}/auth/me/")
    assert response.status_code == 403
    assert response.json()["code"] == "session_ended"


def test_sign_out(console):
    client, _ = console()
    assert client.post(f"{BASE}/auth/sign-out/").status_code == 204
    assert client.get(f"{BASE}/auth/me/").status_code == 403


def test_sign_in_needs_the_csrf_token(make_staff):
    account = make_staff()
    client = APIClient(enforce_csrf_checks=True)
    response = sign_in(client, account)
    assert response.status_code == 403
    assert response.json()["code"] == "csrf_failed"

    token = client.get(f"{BASE}/auth/csrf/").json()["csrf_token"]
    client.credentials(HTTP_X_CSRFTOKEN=token)
    assert sign_in(client, account).status_code == 200


def test_permissions_are_checked_per_role(console):
    client, _ = console("billing")
    assert client.get(f"{BASE}/onboarding/requests/").status_code == 200  # can view
    response = client.get(f"{BASE}/audit-log/")
    assert response.status_code == 403
    assert response.json()["code"] == "permission_denied"


# --- invitations and 2-step resets ----------------------------------------------------------


def test_invite_then_join(console, django_capture_on_commit_callbacks):
    admin_client, _ = console("super_admin", name="Selasi Amedzro")
    with django_capture_on_commit_callbacks(execute=True):
        response = admin_client.post(
            f"{BASE}/team/invitations/",
            {"email": "Efua@KenteEdu.test", "full_name": "Efua Mensah", "role": "support"},
            format="json",
        )
    assert response.status_code == 201, response.json()

    [email] = mail.outbox
    assert email.to == ["efua@kenteedu.test"]
    assert "Selasi Amedzro invited you" in email.subject
    token = email.body.split("setup?token=")[1].split()[0]

    client = APIClient()
    opened = client.post(f"{BASE}/auth/setup/inspect/", {"token": token}, format="json")
    assert opened.status_code == 200
    assert opened.json()["role_label"] == "Support"
    secret = opened.json()["authenticator"]["secret"]
    assert opened.json()["authenticator"]["otpauth_uri"].startswith("otpauth://totp/")
    # Opening again shows the same secret (so a refresh doesn't break the scanned code).
    again = client.post(f"{BASE}/auth/setup/inspect/", {"token": token}, format="json")
    assert again.json()["authenticator"]["secret"] == secret

    done = client.post(
        f"{BASE}/auth/setup/complete/",
        {"token": token, "password": "a-new-long-password-9", "code": current_code(secret)},
        format="json",
    )
    assert done.status_code == 201, done.json()
    assert done.json()["staff"]["role"] == "support"
    assert client.get(f"{BASE}/auth/me/").json()["full_name"] == "Efua Mensah"
    assert StaffAccount.objects.get(user__email="efua@kenteedu.test").two_step_enabled

    reused = APIClient().post(f"{BASE}/auth/setup/inspect/", {"token": token}, format="json")
    assert reused.status_code == 400
    assert reused.json()["code"] == "link_invalid"


def test_setup_rejects_a_wrong_code_and_a_weak_password(
    console, django_capture_on_commit_callbacks
):
    admin_client, _ = console()
    with django_capture_on_commit_callbacks(execute=True):
        admin_client.post(
            f"{BASE}/team/invitations/",
            {"email": "kofi@kenteedu.test", "full_name": "Kofi Boateng", "role": "billing"},
            format="json",
        )
    token = mail.outbox[0].body.split("setup?token=")[1].split()[0]
    client = APIClient()
    secret = client.post(f"{BASE}/auth/setup/inspect/", {"token": token}, format="json").json()[
        "authenticator"
    ]["secret"]

    wrong_code = client.post(
        f"{BASE}/auth/setup/complete/",
        {"token": token, "password": "a-new-long-password-9", "code": "000000"},
        format="json",
    )
    assert wrong_code.status_code == 400 and "code" in wrong_code.json()

    weak = client.post(
        f"{BASE}/auth/setup/complete/",
        {"token": token, "password": "123", "code": current_code(secret)},
        format="json",
    )
    assert weak.status_code == 400 and "password" in weak.json()


def test_revoked_invitation_link_stops_working(console, django_capture_on_commit_callbacks):
    admin_client, _ = console()
    with django_capture_on_commit_callbacks(execute=True):
        invitation = admin_client.post(
            f"{BASE}/team/invitations/",
            {"email": "ama@kenteedu.test", "full_name": "Ama Owusu", "role": "support"},
            format="json",
        ).json()
    token = mail.outbox[0].body.split("setup?token=")[1].split()[0]
    assert admin_client.delete(f"{BASE}/team/invitations/{invitation['id']}/").status_code == 204
    response = APIClient().post(f"{BASE}/auth/setup/inspect/", {"token": token}, format="json")
    assert response.json()["code"] == "link_invalid"


def test_only_super_admins_invite(console):
    client, _ = console("developer")
    response = client.post(
        f"{BASE}/team/invitations/",
        {"email": "x@kenteedu.test", "full_name": "X Person", "role": "support"},
        format="json",
    )
    assert response.status_code == 403


def test_reset_two_step(console, make_staff, django_capture_on_commit_callbacks):
    admin_client, _ = console()
    member_client, member = console("developer")
    with django_capture_on_commit_callbacks(execute=True):
        response = admin_client.post(f"{BASE}/team/{member.public_id}/reset-two-step/")
    assert response.status_code == 200
    assert response.json()["two_step_enabled"] is False
    assert member_client.get(f"{BASE}/auth/me/").status_code == 403  # signed out everywhere

    token = mail.outbox[0].body.split("setup?token=")[1].split()[0]
    client = APIClient()
    secret = client.post(f"{BASE}/auth/setup/inspect/", {"token": token}, format="json").json()[
        "authenticator"
    ]["secret"]
    wrong_password = client.post(
        f"{BASE}/auth/setup/complete/",
        {"token": token, "password": "not-my-password", "code": current_code(secret)},
        format="json",
    )
    assert wrong_password.status_code == 400
    done = client.post(
        f"{BASE}/auth/setup/complete/",
        {"token": token, "password": "a-long-password-123", "code": current_code(secret)},
        format="json",
    )
    assert done.status_code == 201
    member.refresh_from_db()
    assert member.two_step_enabled and member.totp_secret == secret


# --- team -----------------------------------------------------------------------------------


def test_team_list(console, make_staff):
    client, _ = console("support")
    make_staff("billing", name="Akwasi Boadi")
    body = client.get(f"{BASE}/team/").json()
    names = [member["full_name"] for member in body["members"]]
    assert "Akwasi Boadi" in names
    billing = next(m for m in body["members"] if m["full_name"] == "Akwasi Boadi")
    assert billing["can_do"] == "Plans, invoices, payments"
    assert billing["two_step_enabled"] is True
    assert {role["role"] for role in body["roles"]} == {
        "super_admin",
        "developer",
        "support",
        "billing",
    }


def test_change_role_and_guard_rails(console, make_staff):
    client, admin = console()
    member = make_staff("support")

    response = client.patch(
        f"{BASE}/team/{member.public_id}/", {"role": "developer"}, format="json"
    )
    assert response.status_code == 200 and response.json()["role"] == "developer"
    assert AuditEvent.objects.filter(action="staff.role_changed").exists()

    own = client.patch(f"{BASE}/team/{admin.public_id}/", {"role": "support"}, format="json")
    assert own.json()["code"] == "cannot_change_self"


def test_cannot_demote_the_only_active_super_admin(make_staff):
    from apps.console.services import team

    only_admin = make_staff("super_admin")
    helper = make_staff("super_admin")
    helper.is_active = False
    helper.save()
    # `helper` is inactive, so it stands in as the caller without counting as an admin.
    with pytest.raises(team.LastSuperAdmin):
        team.change_role(only_admin, "support", by=helper)


def test_reactivate(console, make_staff):
    client, _ = console()
    member = make_staff("support")
    client.post(f"{BASE}/team/{member.public_id}/deactivate/")
    response = client.post(f"{BASE}/team/{member.public_id}/reactivate/")
    assert response.json()["is_active"] is True


# --- settings -------------------------------------------------------------------------------


def test_settings_read_and_change(console):
    client, _ = console()
    body = client.get(f"{BASE}/settings/").json()
    assert body["lockout_threshold"] == 5
    assert body["messaging"]["sms_provider"] == "Arkesel"
    assert "www" in body["domains"]["reserved_subdomains"]

    response = client.patch(
        f"{BASE}/settings/",
        {"lockout_threshold": 3, "onboarding_alert_emails": ["Onboarding@KenteEdu.test"]},
        format="json",
    )
    assert response.status_code == 200
    assert response.json()["onboarding_alert_emails"] == ["onboarding@kenteedu.test"]
    event = AuditEvent.objects.get(action="platform_settings.changed")
    assert "Lock after failed sign-ins 5 → 3" in event.summary


def test_settings_validation_and_permissions(console):
    client, _ = console()
    assert (
        client.patch(f"{BASE}/settings/", {"lockout_threshold": 1}, format="json").status_code
        == 400
    )
    dev_client, _ = console("developer")
    assert dev_client.get(f"{BASE}/settings/").status_code == 200
    assert (
        dev_client.patch(f"{BASE}/settings/", {"company_tin": "C0001"}, format="json").status_code
        == 403
    )


def test_session_marker_is_required(make_staff):
    """A session created outside console sign-in (e.g. the Django admin) isn't enough."""
    account = make_staff()
    client = APIClient()
    client.force_login(account.user)
    assert client.get(f"{BASE}/auth/me/").json()["code"] == "session_ended"
    console_login(client, account)
    assert client.get(f"{BASE}/auth/me/").status_code == 200


def test_setup_links_are_not_kept_in_the_message_log(console, django_capture_on_commit_callbacks):
    from apps.messaging.models import MessageLog

    admin_client, _ = console()
    with django_capture_on_commit_callbacks(execute=True):
        admin_client.post(
            f"{BASE}/team/invitations/",
            {"email": "yaw@kenteedu.test", "full_name": "Yaw Boakye", "role": "support"},
            format="json",
        )
    log = MessageLog.objects.get(purpose="console.invitation")
    assert "token" not in log.body
    assert "setup?token=" in mail.outbox[0].body  # the email itself still has the link

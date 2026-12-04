import time

import pytest
from django.core import mail

from apps.access.models import Role, SchoolAccount
from apps.console import totp

from .conftest import ALIAS, PASSWORD, SchoolClient, last_code

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])

NEW_PASSWORD = "Akwaaba!2026-term"


# --- My profile & security ---------------------------------------------------------------------


def test_profile(member, sign_in):
    teacher = member("teacher", name="Kojo Mensah")
    client = sign_in(teacher)
    response = client.patch("/api/v1/me/profile/", {"display_title": "Mr Mensah"}, format="json")
    assert response.json()["display_title"] == "Mr Mensah"
    # Changing the email needs the current password.
    response = client.patch(
        "/api/v1/me/profile/", {"email": "kojo@northbridge.edu.gh"}, format="json"
    )
    assert response.json()["code"] == "wrong_password"
    response = client.patch(
        "/api/v1/me/profile/",
        {"email": "kojo@northbridge.edu.gh", "phone": "024 330 1020", "current_password": PASSWORD},
        format="json",
    )
    assert response.json()["email"] == "kojo@northbridge.edu.gh"
    assert response.json()["phone_display"] == "024 330 1020"


def test_change_password_keeps_this_device(member, sign_in):
    teacher = member("teacher")
    client, other = sign_in(teacher), sign_in(teacher)
    response = client.post(
        "/api/v1/me/password/",
        {
            "current_password": PASSWORD,
            "new_password": NEW_PASSWORD,
            "confirm_password": NEW_PASSWORD,
        },
        format="json",
    )
    assert response.status_code == 204, response.json()
    assert client.get("/api/v1/me/").status_code == 200
    assert other.get("/api/v1/me/").status_code == 403
    devices = client.get("/api/v1/me/devices/").json()
    assert len(devices) == 1 and devices[0]["this_device"] is True


def test_turn_on_sms_two_step(member, sign_in, sms_outbox):
    teacher = member("teacher", phone="+233244100200")
    client = sign_in(teacher)
    assert client.post("/api/v1/me/two-step/sms/start/").json()["sent_to"] == "024 ••• ••00"
    state = client.post(
        "/api/v1/me/two-step/sms/confirm/", {"code": last_code(sms_outbox)}, format="json"
    ).json()
    assert state["enabled"] is True and state["method"] == "sms"
    # From now on, signing in asks for a code.
    body = (
        SchoolClient()
        .post(
            "/api/v1/auth/sign-in/",
            {"identifier": teacher.user.email, "password": PASSWORD},
            format="json",
        )
        .json()
    )
    assert body["status"] == "two_step_required"


def test_set_up_an_authenticator_app(member, sign_in):
    client = sign_in(member("teacher"))
    secret = client.post("/api/v1/me/two-step/authenticator/start/").json()["secret"]
    code = totp.code_at_step(secret, totp.step_at(time.time()))
    state = client.post(
        "/api/v1/me/two-step/authenticator/confirm/", {"code": code}, format="json"
    ).json()
    assert state["method"] == "totp" and state["authenticator_ready"] is True
    off = client.post(
        "/api/v1/me/two-step/disable/", {"current_password": PASSWORD}, format="json"
    ).json()
    assert off["enabled"] is False


def test_admins_cant_turn_two_step_off(member, sign_in):
    client = sign_in(member("school_admin"))
    response = client.post(
        "/api/v1/me/two-step/disable/", {"current_password": PASSWORD}, format="json"
    )
    assert response.status_code == 403 and response.json()["code"] == "two_step_required"


def test_signed_in_devices(member, sign_in):
    teacher = member("teacher")
    client = sign_in(teacher)
    sign_in(teacher)
    devices = client.get("/api/v1/me/devices/").json()
    assert len(devices) == 2
    other = next(d for d in devices if not d["this_device"])
    assert client.delete(f"/api/v1/me/devices/{other['id']}/").status_code == 204
    assert len(client.get("/api/v1/me/devices/").json()) == 1


# --- Settings → Users ----------------------------------------------------------------------------


@pytest.fixture
def admin(member):
    return member("school_admin", email="a.owusu@northbridge.edu.gh", name="Ama Owusu")


def test_teachers_cant_manage_users(member, sign_in):
    response = sign_in(member("teacher")).get("/api/v1/settings/users/")
    assert response.status_code == 403 and response.json()["code"] == "permission_denied"


def test_user_list_and_figures(admin, member, sign_in):
    member("teacher", name="Kojo Mensah")
    member("parent", email=None, phone="+233244102209", name="Grace Boateng")
    member("teacher", name="Kwesi Asante", status="suspended")
    client = sign_in(admin)
    listing = client.get("/api/v1/settings/users/").json()
    assert listing["count"] == 4
    assert listing["results"][0]["full_name"] == "Ama Owusu"
    grace = next(u for u in listing["results"] if u["full_name"] == "Grace Boateng")
    assert grace["contact"] == "024 410 2209" and grace["role"]["name"] == "Parent"
    assert client.get("/api/v1/settings/users/", {"role": "teacher"}).json()["count"] == 2
    assert client.get("/api/v1/settings/users/", {"q": "0244102209"}).json()["count"] == 1
    figures = client.get("/api/v1/settings/users/stats/").json()
    assert figures["users"] == 3  # suspended people don't count
    assert figures["active_this_week"] == 1  # only the admin has signed in


def test_suspend_signs_them_out(admin, member, sign_in):
    teacher = member("teacher")
    teacher_client = sign_in(teacher)
    client = sign_in(admin)
    response = client.post(
        f"/api/v1/settings/users/{teacher.public_id}/suspend/",
        {"reason": "Left the school"},
        format="json",
    )
    assert response.json()["status"] == "suspended"
    assert teacher_client.get("/api/v1/me/").status_code == 403
    assert (
        client.post(f"/api/v1/settings/users/{teacher.public_id}/reactivate/").json()["status"]
        == "active"
    )


def test_guard_rails(admin, member, sign_in):
    client = sign_in(admin)
    me = client.post(f"/api/v1/settings/users/{admin.public_id}/suspend/", {}, format="json")
    assert me.status_code == 403
    boss = member("super_admin")
    response = client.patch(
        f"/api/v1/settings/users/{boss.public_id}/", {"role": "teacher"}, format="json"
    )
    assert response.status_code == 403


def test_the_last_admin_cant_be_demoted(member, sign_in):
    admin = member("school_admin")
    manager = Role.objects.create(
        key="office_manager", name="Office manager", permissions={"users": ["view", "edit"]}
    )
    office = member("teacher")
    SchoolAccount.objects.filter(pk=office.pk).update(role=manager)
    client = sign_in(office)
    response = client.patch(
        f"/api/v1/settings/users/{admin.public_id}/", {"role": "teacher"}, format="json"
    )
    assert response.status_code == 403
    assert "at least one active admin" in response.json()["detail"]


def test_change_role_and_admin_reset(admin, member, sign_in):
    teacher = member("teacher")
    client = sign_in(admin)
    response = client.patch(
        f"/api/v1/settings/users/{teacher.public_id}/", {"role": "accountant"}, format="json"
    )
    assert response.json()["role"]["key"] == "accountant"
    sent = client.post(f"/api/v1/settings/users/{teacher.public_id}/reset-password/").json()
    assert sent["sent_by"] == "email"
    assert "Ama Owusu sent you a link" in mail.outbox[-1].body


def test_bulk_actions(admin, member, sign_in):
    a, b = member("teacher"), member("teacher")
    client = sign_in(admin)
    response = client.post(
        "/api/v1/settings/users/bulk/",
        {"action": "suspend", "ids": [str(a.public_id), str(b.public_id), str(admin.public_id)]},
        format="json",
    ).json()
    assert response["done"] == 2
    assert [r["ok"] for r in response["results"]] == [True, True, False]


# --- Roles & permissions -------------------------------------------------------------------------


def test_roles_list(admin, sign_in):
    client = sign_in(admin)
    roles = {r["key"]: r for r in client.get("/api/v1/settings/roles/").json()}
    assert roles["super_admin"]["is_system"] is True
    assert roles["school_admin"]["users"] == 1
    assert roles["accountant"]["module"] == "fees" and roles["accountant"]["module_enabled"]
    assert roles["driver"]["module_enabled"] is False  # transport is off
    catalogue = client.get("/api/v1/settings/roles/catalogue/").json()
    transport = next(m for m in catalogue["modules"] if m["key"] == "transport")
    assert transport["enabled"] is False


def test_create_edit_delete_a_role(admin, sign_in):
    client = sign_in(admin)
    created = client.post(
        "/api/v1/settings/roles/",
        {"name": "Head of Department", "copy_from": "teacher", "data_scope": "all"},
        format="json",
    )
    assert created.status_code == 201, created.json()
    key = created.json()["key"]
    assert key == "head_of_department"
    assert created.json()["permissions"]["attendance"] == ["view", "create", "edit", "export"]

    edited = client.patch(
        f"/api/v1/settings/roles/{key}/", {"permissions": {"students": ["export"]}}, format="json"
    )
    assert edited.json()["permissions"] == {"students": ["view", "export"]}
    bad = client.patch(
        f"/api/v1/settings/roles/{key}/", {"permissions": {"settings": ["delete"]}}, format="json"
    )
    assert bad.json()["code"] == "invalid_permissions"
    assert client.delete(f"/api/v1/settings/roles/{key}/").status_code == 204


def test_system_and_admin_roles_are_protected(admin, sign_in):
    client = sign_in(admin)
    assert (
        client.patch(
            "/api/v1/settings/roles/super_admin/", {"name": "Boss"}, format="json"
        ).status_code
        == 403
    )
    response = client.patch(
        "/api/v1/settings/roles/school_admin/",
        {"permissions": {"students": ["view"]}},
        format="json",
    ).json()
    assert "users" in response["permissions"] and "roles" in response["permissions"]
    assert client.delete("/api/v1/settings/roles/teacher/").status_code == 204  # nobody has it
    assert client.delete("/api/v1/settings/roles/school_admin/").status_code == 403


def test_a_role_in_use_cant_be_deleted(admin, member, sign_in):
    member("teacher")
    response = sign_in(admin).delete("/api/v1/settings/roles/teacher/")
    assert response.status_code == 409 and response.json()["code"] == "role_in_use"


def test_turned_off_modules(member, school):
    """SchoolPermission: a module that's off answers module_off (screen 15); a missing
    permission answers permission_denied (screen 14)."""
    from types import SimpleNamespace

    from rest_framework.exceptions import PermissionDenied

    from apps.access.authentication import ModuleOff, SchoolPermission
    from apps.tenancy.middleware import resolve

    driver = member("driver")
    request = SimpleNamespace(
        auth=driver, method="GET", _request=SimpleNamespace(school=resolve("northbridge"))
    )

    def check(required):
        return SchoolPermission().has_permission(
            request, SimpleNamespace(permission_required=required)
        )

    with pytest.raises(ModuleOff):
        check(("transport", "view"))  # transport is off at this school
    with pytest.raises(PermissionDenied) as denied:
        check(("fees", "view"))
    assert denied.value.get_codes() == "permission_denied"
    assert check(("students", "view")) is True

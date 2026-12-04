"""G4: the console's "2-step for school admins" applies at every school; with it off, each
school decides per role (Roles & permissions → Require two-step verification)."""

import pytest

from apps.access import platform_rules
from apps.access.models import Role
from apps.console.models import PlatformSettings

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])

ROLES = "/api/v1/settings/roles"


def _platform(on: bool):
    settings_ = PlatformSettings.load()
    settings_.require_two_step_for_school_admins = on
    settings_.save()
    platform_rules.forget()


def test_kenteedu_requires_two_step_for_school_admins(school, member, sign_in):
    _platform(True)
    head = member("school_admin", name="Ama Owusu", phone="+233244000111")
    Role.objects.filter(key="school_admin").update(requires_two_step=False)
    head.refresh_from_db()
    assert head.two_step_enforced is True  # the platform's rule, whatever the role says

    client = sign_in(head)
    role = client.get(f"{ROLES}/school_admin/").json()
    assert role["two_step_forced"] is True
    refused = client.patch(
        f"{ROLES}/school_admin/", {"requires_two_step": False}, format="json"
    ).json()
    assert refused["code"] == "two_step_forced"
    me = client.get("/api/v1/me/").json()
    assert me["two_step"]["required"] is True
    assert me["two_step"]["required_reason"] == "Required for School Admins"


def test_with_the_rule_off_each_school_decides(school, member, sign_in):
    _platform(False)
    Role.objects.filter(key="school_admin").update(requires_two_step=False)
    head = member("school_admin", name="Ama Owusu", phone="+233244000111")
    assert head.two_step_enforced is False

    client = sign_in(head)
    assert client.get(f"{ROLES}/school_admin/").json()["two_step_forced"] is False
    # The school turns it on for its teachers.
    saved = client.patch(f"{ROLES}/teacher/", {"requires_two_step": True}, format="json")
    assert saved.status_code == 200, saved.json()
    teacher = member("teacher", name="Kojo Mensah")
    assert teacher.two_step_enforced is True
    _platform(True)

"""Support sign-in end to end, the admin password reset, the Usage card and extending a
trial or grace period."""

from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from django.test import TestCase
from django.utils import timezone

from apps.access.models import PasswordResetLink, SchoolAccount
from apps.access.tests.conftest import SchoolClient
from apps.audit.models import AuditEvent
from apps.notifications.models import Notification
from apps.support import services
from apps.support.models import SupportSession
from apps.tenancy.context import use_platform_database

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])


def _base(school) -> str:
    return f"/api/v1/console/schools/{school.public_id}"


def _ticket(url: str) -> str:
    return parse_qs(urlparse(url).query)["ticket"][0]


def _support_accounts():
    return SchoolAccount.objects.filter(user__email__startswith="kenteedu-support-")


def test_ask_approve_look_and_end(school, member, sign_in, billing_console):
    admin = member("school_admin", name="Ama Owusu")
    staff, _ = billing_console("support")

    asked = staff.post(
        f"{_base(school)}/support/", {"reason": "Can't find Term 2 fees"}, format="json"
    )
    assert asked.status_code == 201, asked.json()
    session = asked.json()
    assert session["status"] == "requested"
    note = Notification.objects.get(recipient=admin.user)
    assert note.link == "/settings/support-access"
    # Asking again returns the same request.
    again = staff.post(f"{_base(school)}/support/", {"reason": "Again please"}, format="json")
    assert again.json()["id"] == session["id"]
    not_yet = staff.post(f"{_base(school)}/support/{session['id']}/open/")
    assert not_yet.json()["code"] == "not_approved"

    office = sign_in(admin)
    listed = office.get("/api/v1/settings/support-access/").json()
    assert [s["id"] for s in listed["waiting"]] == [session["id"]] and listed["can_answer"]
    approved = office.post(f"/api/v1/settings/support-access/{session['id']}/approve/")
    assert approved.json()["status"] == "approved"
    assert approved.json()["approved_by"] == "Ama Owusu"

    url = staff.post(f"{_base(school)}/support/{session['id']}/open/").json()["url"]
    assert url.startswith("https://northbridge.example.test/support/enter?ticket=")
    browser = SchoolClient()
    entered = browser.post("/api/v1/auth/support/enter/", {"ticket": _ticket(url)}, format="json")
    assert entered.json() == {"status": "signed_in"}
    me = browser.get("/api/v1/me/").json()
    assert me["support"]["staff_name"].startswith("Staff Member")
    assert me["role"]["kind"] == "support"
    assert me["permissions"]["students"] == ["view"]

    # View only.
    assert browser.get("/api/v1/students/").status_code == 200
    refused = browser.post("/api/v1/announcements/", {"title": "x"}, format="json")
    assert refused.status_code == 403 and refused.json()["code"] == "support_view_only"
    # A link works once.
    used = SchoolClient().post(
        "/api/v1/auth/support/enter/", {"ticket": _ticket(url)}, format="json"
    )
    assert used.json()["code"] == "invalid_support_link"
    # The school's users don't include support.
    users = office.get("/api/v1/settings/users/").json()["results"]
    assert not any("KenteEdu support" in u["full_name"] for u in users)

    ended = office.post(f"/api/v1/settings/support-access/{session['id']}/end/")
    assert ended.json()["status"] == "ended" and ended.json()["ended_by"] == "Ama Owusu"
    assert browser.get("/api/v1/me/").status_code in (401, 403)
    assert not _support_accounts().exists()  # hidden again
    with use_platform_database():
        actions = set(AuditEvent.objects.values_list("action", flat=True))
    assert {
        "support.requested",
        "support.approved",
        "support.signed_in",
        "support.ended",
    } <= actions


def test_settings_decide_who_and_whether_schools_approve(school, member, billing_console):
    from apps.console.models import PlatformSettings

    member("school_admin")
    found = PlatformSettings.load()
    found.support_sign_in_requires_school_approval = False
    found.save()
    staff, _ = billing_console("support")
    straight = staff.post(
        f"{_base(school)}/support/", {"reason": "Quick look"}, format="json"
    ).json()
    assert straight["status"] == "approved"
    assert staff.post(f"{_base(school)}/support/{straight['id']}/open/").status_code == 200

    found.support_sign_in_super_admin_only = True
    found.save()
    other, _ = billing_console("support")
    assert (
        other.post(f"{_base(school)}/support/", {"reason": "Look"}, format="json").status_code
        == 403
    )
    billing, _ = billing_console("billing")
    assert (
        billing.post(f"{_base(school)}/support/", {"reason": "Look"}, format="json").status_code
        == 403
    )


def test_requests_lapse_and_can_be_declined(school, member, sign_in, billing_console):
    admin = member("school_admin")
    staff, _ = billing_console("support")
    first = staff.post(
        f"{_base(school)}/support/", {"reason": "Look at fees"}, format="json"
    ).json()
    office = sign_in(admin)
    declined = office.post(
        f"/api/v1/settings/support-access/{first['id']}/decline/",
        {"note": "Not today"},
        format="json",
    ).json()
    assert declined["status"] == "declined" and declined["decline_note"] == "Not today"
    teacher = sign_in(member("teacher"))
    second = staff.post(f"{_base(school)}/support/", {"reason": "Look again"}, format="json").json()
    assert (
        teacher.post(f"/api/v1/settings/support-access/{second['id']}/approve/").status_code == 403
    )
    services.tidy(now=timezone.now() + timedelta(hours=3))
    assert SupportSession.objects.get(public_id=second["id"]).status == "expired"


def test_reset_an_admins_password(school, member, sign_in, billing_console, mailoutbox):
    admin = member("school_admin", name="Ama Owusu")
    teacher = member("teacher")
    version = admin.credentials_version
    staff, _ = billing_console("support")
    admins = staff.get(f"{_base(school)}/admins/").json()
    assert [a["full_name"] for a in admins["admins"]] == ["Ama Owusu"]
    with TestCase.captureOnCommitCallbacks(using=ALIAS, execute=True):  # the school's mail
        sent = staff.post(f"{_base(school)}/admins/{admin.public_id}/reset-password/")
    assert sent.json() == {"sent_by": ["email"]}
    admin.refresh_from_db()
    assert admin.credentials_version == version + 1  # signed out everywhere
    assert PasswordResetLink.objects.filter(user=admin.user, used_at__isnull=True).exists()
    assert any("reset-password?token=" in m.body for m in mailoutbox)
    assert (
        staff.post(f"{_base(school)}/admins/{teacher.public_id}/reset-password/").status_code == 404
    )
    billing, _ = billing_console("billing")
    assert (
        billing.post(f"{_base(school)}/admins/{admin.public_id}/reset-password/").status_code == 403
    )


def test_the_usage_card(school, member, billing_console):
    member("school_admin")
    member("parent", email=None, phone="+233244000111")
    staff, _ = billing_console("support")
    usage = staff.get(f"{_base(school)}/usage/").json()
    assert usage["available"] is True
    assert usage["accounts"]["staff"]["active"] == 1
    assert usage["accounts"]["parent"]["active"] == 1
    assert usage["students"]["active"] == 0
    assert set(usage["storage"]) >= {"documents", "photos", "newsletter_pictures", "database_bytes"}


def test_extend_trial_and_grace(school, billing_console):
    from apps.billing.models import Invoice
    from apps.tenancy import statuses
    from apps.tenancy.models import Subscription

    staff, _ = billing_console("billing")
    path = f"/api/v1/console/billing/subscriptions/{school.public_id}/extend/"
    with use_platform_database():
        subscription = Subscription.objects.get(school=school)
        old = subscription.trial_ends_on
    options = staff.get(path).json()
    assert options["trial"]["can"] is True and options["grace"]["can"] is False
    assert (
        staff.post(
            path, {"kind": "trial", "days": 31, "reason": "x y z"}, format="json"
        ).status_code
        == 400
    )
    done = staff.post(path, {"kind": "trial", "days": 10, "reason": "Exams week"}, format="json")
    assert done.json()["trial"]["ends_on"] == (old + timedelta(days=10)).isoformat()

    today = timezone.localdate()
    with use_platform_database():
        Invoice.objects.create(
            number="KE-2026-9001",
            school=school,
            kind=Invoice.Kind.PERIOD,
            period_starts_on=today - timedelta(days=40),
            issued_on=today - timedelta(days=40),
            due_on=today - timedelta(days=20),
            grace_ends_on=today - timedelta(days=5),
            grace_action_on=today - timedelta(days=4),
            total=500,
        )
        Subscription.objects.filter(pk=subscription.pk).update(
            status=Subscription.Status.READ_ONLY, held="read_only"
        )
        school.status = statuses.READ_ONLY
        school.save()
    grace = staff.post(path, {"kind": "grace", "days": 7, "reason": "Paying Friday"}, format="json")
    assert grace.status_code == 200, grace.json()
    with use_platform_database():
        invoice = Invoice.objects.get(number="KE-2026-9001")
        school.refresh_from_db()
        subscription.refresh_from_db()
    assert invoice.grace_ends_on == today + timedelta(days=7) and invoice.grace_action_on is None
    assert school.status == statuses.ACTIVE and subscription.held == ""
    support, _ = billing_console("support")
    assert (
        support.post(
            path, {"kind": "grace", "days": 1, "reason": "x y z"}, format="json"
        ).status_code
        == 403
    )

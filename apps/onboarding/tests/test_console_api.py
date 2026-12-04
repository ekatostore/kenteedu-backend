import csv
import io
from datetime import datetime, time, timedelta

import pytest
from django.core import mail
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.core.testing import next_working_day
from apps.notifications.models import Notification
from apps.onboarding.models import Demo, OnboardingRequest

BASE = "/api/v1/console/onboarding"
pytestmark = pytest.mark.django_db


@pytest.fixture
def submit(api_client, join_payload, django_capture_on_commit_callbacks):
    """Send a join request through the public API, as the website does."""

    def send(**overrides):
        with django_capture_on_commit_callbacks(execute=True):
            response = api_client.post(
                "/api/v1/onboarding/requests/", join_payload(**overrides), format="json"
            )
        assert response.status_code == 201, response.json()
        return OnboardingRequest.objects.get(reference=response.json()["reference"])

    return send


def test_new_requests_notify_everyone_who_handles_onboarding(console, submit, make_staff):
    _, admin = console("super_admin")
    support = make_staff("support")
    billing = make_staff("billing")

    request_obj = submit()

    recipients = set(Notification.objects.values_list("recipient", flat=True))
    assert recipients == {admin.user_id, support.user_id}  # billing doesn't handle onboarding
    assert billing.user_id not in recipients
    notification = Notification.objects.filter(recipient=admin.user).get()
    assert notification.title == f"New onboarding request · {request_obj.school_name}"
    assert notification.link == f"/onboarding/requests/{request_obj.public_id}"

    addressed = [message.to for message in mail.outbox]
    assert [admin.user.email] in addressed and [support.user.email] in addressed
    assert ["team@example.test"] in addressed  # the shared inbox from settings
    event = AuditEvent.objects.get(action="onboarding_request.team_notified")
    assert event.summary.startswith("In-app to 2 people · email to 2")


def test_list_filters_and_pages(console, submit):
    client, staff = console("support")
    first = submit(school__name="Accra Grace Academy")
    submit(school__name="Volta Star Academy", contact__email="edem@volta.test")
    OnboardingRequest.objects.filter(pk=first.pk).update(owner=staff.user, status="contacted")

    body = client.get(f"{BASE}/requests/", {"page_size": 1}).json()
    assert body["count"] == 2 and body["total_pages"] == 2 and len(body["results"]) == 1

    contacted = client.get(f"{BASE}/requests/", {"stage": "contacted"}).json()["results"]
    assert [r["school_name"] for r in contacted] == ["Accra Grace Academy"]
    mine = client.get(f"{BASE}/requests/", {"owner": "me"}).json()["results"]
    assert mine[0]["owner"]["full_name"] == staff.user.full_name
    unowned = client.get(f"{BASE}/requests/", {"owner": "none"}).json()["results"]
    assert [r["school_name"] for r in unowned] == ["Volta Star Academy"]
    found = client.get(f"{BASE}/requests/", {"q": "volta"}).json()["results"]
    assert len(found) == 1
    assert found[0]["student_band_label"] == "200 – 499"
    by_phone = client.get(f"{BASE}/requests/", {"q": "024 412"}).json()["count"]
    assert by_phone == 2


def test_summary_counts_and_new_since_last_seen(console, submit):
    client, _ = console("support")
    submit()
    summary = client.get(f"{BASE}/requests/summary/").json()
    assert summary["counts"]["new"] == 1 and summary["counts"]["all"] == 1
    assert summary["new_since_last_seen"] == 1

    assert client.post(f"{BASE}/requests/mark-seen/").status_code == 204
    assert client.get(f"{BASE}/requests/summary/").json()["new_since_last_seen"] == 0


def test_detail_has_everything_screen_12_needs(console, submit):
    client, _ = console("support")
    request_obj = submit(school__student_band="500-999", needs__plan="yearly")
    body = client.get(f"{BASE}/requests/{request_obj.public_id}/").json()
    assert body["reference"] == request_obj.reference
    assert body["contact_phone_display"] == "024 412 3456"
    assert body["optional_module_labels"] == ["Fees & payments", "Transport"]
    assert body["estimates"][0]["total"] == 48_750
    assert [s["stage"] for s in body["next_stages"]] == [
        "contacted",
        "demo_booked",
        "approved",
        "declined",
    ]
    assert body["pipeline"][0] == {
        "stage": "new",
        "label": "New",
        "reached_at": body["received_at"],
        "current": True,
    }


def test_assign_to_me_and_unassign(console, submit):
    client, staff = console("support")
    request_obj = submit()
    url = f"{BASE}/requests/{request_obj.public_id}/assign/"

    assert client.post(url, {"owner": "me"}, format="json").json()["owner"]["id"] == str(
        staff.public_id
    )
    assert client.post(url, {"owner": None}, format="json").json()["owner"] is None
    bad = client.post(url, {"owner": "not-a-person"}, format="json")
    assert bad.status_code == 400 and bad.json()["code"] == "invalid_owner"
    summaries = list(
        AuditEvent.objects.filter(action="onboarding_request.assigned").values_list(
            "summary", flat=True
        )
    )
    assert f"Assigned to {staff.user.full_name}" in summaries and "Unassigned" in summaries


def test_stage_changes_are_checked(console, submit):
    client, _ = console("developer")
    request_obj = submit()
    url = f"{BASE}/requests/{request_obj.public_id}/transition/"

    moved = client.post(url, {"to": "contacted", "expected_stage": "new"}, format="json")
    assert moved.status_code == 200 and moved.json()["stage"] == "contacted"
    request_obj.refresh_from_db()
    assert request_obj.contacted_at is not None

    stale = client.post(url, {"to": "approved", "expected_stage": "new"}, format="json")
    assert stale.status_code == 409
    assert stale.json()["code"] == "stage_changed"
    assert stale.json()["current_stage"] == "contacted"

    backwards = client.post(url, {"to": "new"}, format="json")
    assert backwards.status_code == 400 and backwards.json()["code"] == "invalid_transition"

    no_reason = client.post(url, {"to": "declined"}, format="json")
    assert no_reason.json()["code"] == "reason_required"
    declined = client.post(url, {"to": "declined", "reason": "Not in Ghana"}, format="json")
    assert declined.json()["decline_reason"] == "Not in Ghana"


def test_billing_can_look_but_not_change(console, submit):
    client, _ = console("billing")
    request_obj = submit()
    assert client.get(f"{BASE}/requests/{request_obj.public_id}/").status_code == 200
    response = client.post(
        f"{BASE}/requests/{request_obj.public_id}/transition/", {"to": "contacted"}, format="json"
    )
    assert response.status_code == 403


def test_notes_and_activity(console, submit):
    client, staff = console("support")
    request_obj = submit()
    url = f"{BASE}/requests/{request_obj.public_id}"

    note = client.post(f"{url}/notes/", {"body": "Called; they want a demo."}, format="json")
    assert note.status_code == 201
    assert client.get(f"{url}/notes/").json()[0]["author"]["full_name"] == staff.user.full_name

    activity = client.get(f"{url}/activity/").json()
    labels = [item["action_label"] for item in activity]
    assert "Added note" in labels
    assert "Notified team" in labels
    assert "Sent confirmation" in labels
    created = next(item for item in activity if item["action"] == "onboarding_request.created")
    assert created["summary"] == "Request submitted from the website by Ama Owusu"
    assert created["who"] == "Website visitor"


def _demo_body(host, **overrides):
    body = {
        "method": "online",
        "date": next_working_day(timezone.localdate() + timedelta(days=1)).isoformat(),
        "start_time": "09:30",
        "duration_minutes": 30,
        "host": str(host.public_id),
        "meeting_link": "https://meet.google.com/abc-defg-hij",
        "notify_school": True,
        "move_to_demo_booked": True,
    }
    body.update(overrides)
    return body


def test_book_a_demo(console, submit, sms_outbox, django_capture_on_commit_callbacks):
    client, staff = console("support", name="Efua Mensah")
    request_obj = submit()
    mail.outbox.clear()
    sms_outbox.clear()

    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(
            f"{BASE}/requests/{request_obj.public_id}/demos/", _demo_body(staff), format="json"
        )

    assert response.status_code == 201, response.json()
    assert response.json()["host"]["full_name"] == "Efua Mensah"
    request_obj.refresh_from_db()
    assert request_obj.status == "demo_booked"
    [sms] = sms_outbox
    assert "online demo" in sms.message and "Efua Mensah" in sms.message
    [email] = mail.outbox
    assert email.to == [request_obj.contact_email]
    assert "meet.google.com" in email.body
    assert email.reply_to == [staff.user.email]


def test_a_host_cannot_be_double_booked(console, submit):
    client, staff = console("support")
    first, second = submit(), submit(contact__email="other@school.test")
    url = f"{BASE}/requests/{{}}/demos/"
    ok = client.post(url.format(first.public_id), _demo_body(staff), format="json")
    assert ok.status_code == 201
    clash = client.post(
        url.format(second.public_id), _demo_body(staff, start_time="09:45"), format="json"
    )
    assert clash.status_code == 409 and clash.json()["code"] == "host_unavailable"
    after = client.post(
        url.format(second.public_id), _demo_body(staff, start_time="10:00"), format="json"
    )
    assert after.status_code == 201  # straight after is fine


def test_demo_slot_rules(console, submit):
    client, staff = console("support")
    request_obj = submit()
    url = f"{BASE}/requests/{request_obj.public_id}/demos/"
    early = client.post(url, _demo_body(staff, start_time="07:00"), format="json")
    assert early.status_code == 400 and "start_time" in early.json()
    saturday = timezone.localdate() + timedelta(days=1)
    while saturday.weekday() != 5:
        saturday += timedelta(days=1)
    weekend = client.post(url, _demo_body(staff, date=saturday.isoformat()), format="json")
    assert weekend.status_code == 400 and "date" in weekend.json()


def test_cancel_a_demo(console, submit):
    client, staff = console("support")
    request_obj = submit()
    demo = client.post(
        f"{BASE}/requests/{request_obj.public_id}/demos/",
        _demo_body(staff, notify_school=False),
        format="json",
    ).json()
    response = client.post(f"{BASE}/demos/{demo['id']}/cancel/")
    assert response.json()["status"] == "cancelled"
    assert Demo.objects.get().cancelled_at is not None
    again = client.post(f"{BASE}/demos/{demo['id']}/cancel/")
    assert again.status_code == 400


def test_hosts_with_their_bookings(console, submit):
    client, staff = console("support")
    request_obj = submit()
    body = _demo_body(staff, notify_school=False)
    client.post(f"{BASE}/requests/{request_obj.public_id}/demos/", body, format="json")
    hosts = client.get(f"{BASE}/hosts/", {"date": body["date"]}).json()["hosts"]
    me = next(host for host in hosts if host["id"] == str(staff.public_id))
    assert len(me["booked"]) == 1
    start = timezone.localtime(datetime.fromisoformat(me["booked"][0]["starts_at"]))
    assert start.time() == time(9, 30)


def test_export_is_safe_and_audited(console, submit):
    client, _ = console("support")
    submit(school__name='=HYPERLINK("http://evil")')
    response = client.get(f"{BASE}/requests/export/")
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/csv")
    text = b"".join(response.streaming_content).decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(text)))
    assert rows[0][:3] == ["Reference", "Received", "Stage"]
    assert rows[1][3].startswith("'=HYPERLINK")
    assert AuditEvent.objects.filter(action="onboarding_requests.exported").exists()

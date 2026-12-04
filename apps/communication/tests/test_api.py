"""Communication API against the test school database: the notification centre and settings,
message templates, announcements (audiences, channels, scheduling, reading) and chat."""

from datetime import timedelta

import pytest
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from apps.access.models import SchoolAccount
from apps.communication.models import Announcement, MessageTemplate
from apps.communication.services import announcements, notify, templates
from apps.notifications import events
from apps.notifications.models import Notification
from apps.people.models import Student

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])


# --- notifications ------------------------------------------------------------------------------


def test_notification_centre_and_settings(school, member, sign_in):
    head = member("school_admin", name="Head Teacher")
    client = sign_in(head)
    notify.notify(
        school,
        events.STAFF_JOINED,
        accounts=[head],
        title="New staff joined",
        body="Comfort Addo accepted their invitation",
        dedupe="joined:1",
    )
    notify.notify(school, events.STAFF_JOINED, accounts=[head], title="Again", dedupe="joined:1")
    listed = client.get("/api/v1/notifications/").json()
    assert listed["count"] == 1 and listed["results"][0]["title"] == "New staff joined"
    assert listed["unread"]["total"] == 1 and listed["unread"]["by_category"]["system"] == 1

    prefs = {
        p["event"]: p for p in client.get("/api/v1/notifications/preferences/").json()["results"]
    }
    assert events.STUDENT_ABSENT not in prefs  # a parent's event
    assert events.NEW_MESSAGE not in prefs  # Messaging is off at this school
    assert prefs[events.NEW_ANNOUNCEMENT]["locked"] == ["email", "sms"]
    saved = client.put(
        "/api/v1/notifications/preferences/",
        {
            "preferences": [
                {"event": events.STAFF_JOINED, "in_app": False, "sms": True, "email": False},
                {"event": events.NEW_ANNOUNCEMENT, "in_app": True, "sms": True, "email": True},
            ]
        },
        format="json",
    ).json()
    rows = {p["event"]: p for p in saved["results"]}
    assert rows[events.STAFF_JOINED]["in_app"] is False
    assert rows[events.NEW_ANNOUNCEMENT]["sms"] is False  # the sender decides
    delivery = notify.notify(school, events.STAFF_JOINED, accounts=[head], title="Muted")
    assert delivery.in_app == 0

    client.post("/api/v1/notifications/read-all/")
    assert client.get("/api/v1/notifications/counts/").json()["total"] == 0


def test_a_new_staff_member_joining_tells_the_admins(school, member, sign_in, client_):
    import re

    head = member("school_admin", name="Head Teacher")
    invited = sign_in(head).post(
        "/api/v1/settings/users/invitations/",
        {"full_name": "Comfort Addo", "identifier": "c.addo@northbridge.edu.gh", "role": "teacher"},
        format="json",
    )
    assert invited.status_code == 201, invited.json()
    token = re.search(r"accept-invitation\?token=([\w-]+)", mail.outbox[-1].body).group(1)
    accepted = client_.post(
        "/api/v1/auth/invitation/accept/",
        {
            "token": token,
            "full_name": "Comfort Addo",
            "password": "Kente-Garden#42",
            "confirm_password": "Kente-Garden#42",
            "accept_terms": True,
        },
        format="json",
    )
    assert accepted.status_code == 201, accepted.json()  # signed in: a new session
    notice = Notification.objects.get(recipient=head.user, event=events.STAFF_JOINED)
    assert notice.body == "Comfort Addo accepted their invitation (Teacher)"


# --- templates ----------------------------------------------------------------------------------


def test_message_templates(admin, school, sms_outbox):
    listed = admin.get("/api/v1/message-templates/").json()["results"]
    absent = next(t for t in listed if t["key"] == "student_absent")
    assert absent["system"] and absent["auto"] and absent["sms_info"]["parts"] == 1
    assert absent["preview"]["sms"].startswith("Dear parent, Yaw (JHS 2B)")

    bad = admin.patch(
        f"/api/v1/message-templates/{absent['id']}/",
        {"sms_text": "Hello {guardian_phone}"},
        format="json",
    )
    assert bad.json()["code"] == "unknown_placeholder"
    good = admin.patch(
        f"/api/v1/message-templates/{absent['id']}/",
        {"sms_text": "{student_first_name} is absent today ({date}). - {school_name}"},
        format="json",
    ).json()
    assert good["preview"]["sms"] == "Yaw is absent today (23 Nov 2026). - Northbridge Academy"
    text = templates.text_for(
        school, "student_absent", "sms", {"student_first_name": "Efua", "date": "1 Dec 2026"}
    )
    assert text == "Efua is absent today (1 Dec 2026). - Northbridge Academy"
    MessageTemplate.objects.filter(key="student_absent").update(auto=False)
    assert templates.text_for(school, "student_absent", "sms", {}) is None

    tested = admin.post(
        f"/api/v1/message-templates/{absent['id']}/test/", {"channel": "sms"}, format="json"
    )
    assert tested.json() == {"sent_to": "+233244999999"}
    assert sms_outbox[-1].message.startswith("Yaw is absent today")
    assert admin.delete(f"/api/v1/message-templates/{absent['id']}/").json()["code"] == (
        "system_template"
    )

    own = admin.post(
        "/api/v1/message-templates/",
        {
            "name": "Emergency closure",
            "sms_text": "{school_name} is closed today.",
            "channels": ["sms", "app"],
        },
        format="json",
    )
    assert own.status_code == 201
    preview = admin.post(
        "/api/v1/message-templates/preview/", {"text": "{school_name} " * 30}, format="json"
    ).json()
    assert preview["sms_info"]["parts"] == 4
    assert admin.delete(f"/api/v1/message-templates/{own.json()['id']}/").status_code == 204


# --- announcements ------------------------------------------------------------------------------


def test_send_an_announcement_to_everyone(admin, people, sign_in, sms_outbox):
    mail.outbox.clear()
    estimate = admin.post(
        "/api/v1/announcements/estimate/",
        {"audience": "everyone", "title": "Speech day", "body": "Friday at 10:00."},
        format="json",
    ).json()
    # staff: admin, teacher; parents: Ama, Kofi, Esi (three with phones, all with email)
    assert estimate["people"] == 5 and estimate["app"] == 4
    assert estimate["sms_parts"] == 1 and estimate["credits"] == estimate["sms"]

    before = len(sms_outbox)
    sent = admin.post(
        "/api/v1/announcements/",
        {
            "title": "Speech & Prize-Giving Day",
            "body": "Parents are warmly invited at 10:00.",
            "audience": "everyone",
            "channels": ["app", "sms", "email"],
            "pinned": True,
            "delivery": "now",
        },
        format="json",
    )
    assert sent.status_code == 201, sent.json()
    item = Announcement.objects.get()
    assert item.status == "sent" and item.totals["people"] == 5
    bulk = sms_outbox[before:]
    assert len(bulk) == 1 and len(bulk[0].recipients) == 5
    assert bulk[0].message.startswith("Northbridge Academy: Speech & Prize-Giving Day")
    assert sorted(m.to[0] for m in mail.outbox) == sorted(
        {m.to[0] for m in mail.outbox}
    )  # one copy each, nobody sees the others
    assert all(len(m.to) == 1 for m in mail.outbox)

    mother = sign_in(people["mother"])
    feed = mother.get("/api/v1/announcements/").json()["results"]
    assert [f["title"] for f in feed] == ["Speech & Prize-Giving Day"]
    assert feed[0]["read"] is False and "reach" not in feed[0]
    assert mother.get("/api/v1/notifications/counts/").json()["by_category"]["communication"] == 1
    mother.post(f"/api/v1/announcements/{feed[0]['id']}/read/")
    assert mother.get("/api/v1/notifications/counts/").json()["total"] == 0
    office = admin.get("/api/v1/announcements/").json()["results"][0]
    assert office["reach"]["read"] == 1 and office["reach"]["of"] == 4
    side = admin.get("/api/v1/announcements/side/").json()
    assert side["reach"]["sent_this_month"] == 1 and side["reach"]["sms_credits"] == 5000


def test_teachers_post_to_their_classes_in_app_only(people, sign_in):
    teacher = sign_in(people["teacher"])
    options = teacher.get("/api/v1/announcements/options/").json()
    assert [a["key"] for a in options["audiences"]] == ["classes"]
    assert [c["name"] for c in options["classes"]] == ["JHS 1A"]
    everyone = teacher.post(
        "/api/v1/announcements/",
        {"title": "x", "body": "y", "audience": "everyone", "delivery": "now"},
        format="json",
    )
    assert everyone.status_code == 403
    sms = teacher.post(
        "/api/v1/announcements/",
        {
            "title": "x",
            "body": "y",
            "audience": "classes",
            "channels": ["sms"],
            "classes": [str(people["jhs"].public_id)],
            "delivery": "now",
        },
        format="json",
    )
    assert sms.json()["code"] == "invalid_channels"
    ok = teacher.post(
        "/api/v1/announcements/",
        {
            "title": "JHS 1 maths revision class",
            "body": "Saturday 9:00 in Room 14.",
            "audience": "classes",
            "channels": ["app"],
            "classes": [str(people["jhs"].public_id)],
            "delivery": "now",
        },
        format="json",
    )
    assert ok.status_code == 201, ok.json()
    recipients = {r.name for r in Announcement.objects.get().recipients.all()}
    assert recipients == {"Ama Boateng", "Kofi Darko", "Kojo Mensah"}  # not Primary 5A
    other = sign_in(people["other_parent"])
    assert other.get("/api/v1/announcements/").json()["count"] == 0


def test_schedule_then_send_when_due(admin, people, school):
    later = timezone.now() + timedelta(days=2)
    response = admin.post(
        "/api/v1/announcements/",
        {
            "title": "Fees reminder — Term 1",
            "body": "Please pay by Friday.",
            "audience": "parents",
            "channels": ["app"],
            "delivery": "schedule",
            "scheduled_for": later.isoformat(),
        },
        format="json",
    )
    assert response.json()["status"] == "scheduled"
    past = admin.post(
        "/api/v1/announcements/",
        {
            "title": "x",
            "body": "y",
            "delivery": "schedule",
            "scheduled_for": (timezone.now() - timedelta(hours=1)).isoformat(),
        },
        format="json",
    )
    assert past.status_code == 400
    draft = admin.post(
        "/api/v1/announcements/",
        {"title": "Christmas party notice", "body": "Draft"},
        format="json",
    ).json()
    pending = admin.get("/api/v1/announcements/side/").json()["pending"]
    assert {p["title"]: p["status"] for p in pending} == {
        "Fees reminder — Term 1": "scheduled",
        "Christmas party notice": "draft",
    }

    assert announcements.send_due(school) == 0
    assert announcements.send_due(school, now=later + timedelta(minutes=1)) == 1
    sent = Announcement.objects.get(title="Fees reminder — Term 1")
    assert sent.status == "sent" and sent.totals["app"] == 2
    assert admin.delete(f"/api/v1/announcements/{draft['id']}/").status_code == 204


def test_attachments_are_pdfs_or_images(admin, people):
    pdf = admin.post(
        "/api/v1/attachments/",
        {"file": SimpleUploadedFile('timetable"; x.pdf', b"%PDF-1.7 test", "application/pdf")},
        format="multipart",
    )
    assert pdf.status_code == 201 and pdf.json()["content_type"] == "application/pdf"
    assert '"' not in pdf.json()["filename"]
    fake = admin.post(
        "/api/v1/attachments/",
        {"file": SimpleUploadedFile("notes.pdf", b"not really", "application/pdf")},
        format="multipart",
    )
    assert fake.json()["code"] == "invalid_file"
    made = admin.post(
        "/api/v1/announcements/",
        {
            "title": "Exam timetable",
            "body": "Attached.",
            "audience": "staff",
            "attachment": pdf.json()["id"],
            "delivery": "now",
        },
        format="json",
    ).json()
    download = admin.get(f"/api/v1/announcements/{made['id']}/attachment/")
    assert download.content == b"%PDF-1.7 test"


# --- messages -----------------------------------------------------------------------------------


def test_messaging_is_an_optional_module(people, sign_in):
    response = sign_in(people["teacher"]).get("/api/v1/messages/")
    assert response.status_code == 403 and response.json()["code"] == "module_off"


def test_parents_and_teachers_chat(messaging_on, admin, people, sign_in):
    mother, teacher = sign_in(people["mother"]), sign_in(people["teacher"])
    contacts = [c["full_name"] for c in mother.get("/api/v1/messages/contacts/").json()["results"]]
    assert contacts == ["Ama Owusu", "Kojo Mensah"]  # the office and Efua's class teacher
    other = SchoolAccount.objects.get(pk=people["other_parent"].pk)
    refused = mother.post(
        "/api/v1/messages/",
        {"kind": "direct", "to": str(other.public_id), "text": "Hi"},
        format="json",
    )
    assert refused.status_code == 403 and refused.json()["code"] == "not_contactable"

    teacher_account = SchoolAccount.objects.get(pk=people["teacher"].pk)
    started = mother.post(
        "/api/v1/messages/",
        {
            "kind": "direct",
            "to": str(teacher_account.public_id),
            "text": "Good morning sir, is the revision class compulsory?",
        },
        format="json",
    ).json()
    # C1: a parent's first message to a member of staff waits as a request.
    assert started["status"] == "request" and started["requested_by_me"]
    assert teacher.get("/api/v1/messages/").json()["results"] == []
    inbox = teacher.get("/api/v1/messages/", {"tab": "requests"}).json()["results"]
    assert inbox[0]["title"] == "Ama Boateng" and inbox[0]["unread"] == 1
    assert inbox[0]["subtitle"] == "Parent of Efua (JHS 1A)"
    counts = teacher.get("/api/v1/notifications/counts/").json()
    assert counts["messages"] == 0 and counts["message_requests"] == 1
    assert (
        Notification.objects.get(recipient=people["teacher"].user, event=events.NEW_MESSAGE).title
        == "Message request from Ama Boateng"
    )

    thread = teacher.get(f"/api/v1/messages/{started['id']}/").json()
    assert [m["body"] for m in thread["messages"]] == [
        "Good morning sir, is the revision class compulsory?"
    ]
    # Opening a request doesn't tell the parent it was read: delivered, not read.
    sent = mother.get(f"/api/v1/messages/{started['id']}/").json()["messages"][0]
    assert sent["receipt"]["state"] == "delivered"
    reply = teacher.post(
        f"/api/v1/messages/{started['id']}/", {"text": "Yes, please."}, format="json"
    ).json()
    assert teacher.get("/api/v1/notifications/counts/").json()["total"] == 0
    newer = mother.get(
        f"/api/v1/messages/{started['id']}/", {"after": thread["messages"][0]["id"]}
    ).json()
    assert [m["body"] for m in newer["messages"]] == ["Yes, please."] and reply["mine"]
    assert newer["conversation"]["status"] == "accepted"  # replying accepted the request
    assert teacher.get("/api/v1/messages/").json()["results"][0]["title"] == "Ama Boateng"
    again = teacher.post(
        "/api/v1/messages/",
        {"kind": "direct", "to": str(people["mother"].public_id)},
        format="json",
    ).json()
    assert again["id"] == started["id"]  # one conversation per pair


def test_group_chats(messaging_on, admin, people, sign_in):
    quick = {g["label"] for g in admin.get("/api/v1/messages/quick-groups/").json()["results"]}
    assert {"All JHS 1 teachers", "JHS 1A parents"} <= quick
    group = admin.post(
        "/api/v1/messages/",
        {
            "kind": "group",
            "name": "JHS 1A news",
            "admins_only": True,
            "members": [str(people["teacher"].public_id), str(people["mother"].public_id)],
            "text": "Welcome to the group.",
        },
        format="json",
    )
    assert group.status_code == 201, group.json()
    group_id = group.json()["id"]
    mother = sign_in(people["mother"])
    assert (
        mother.post(f"/api/v1/messages/{group_id}/", {"text": "Thanks"}, format="json").json()[
            "code"
        ]
        == "admins_only"
    )
    assert mother.get(f"/api/v1/messages/{group_id}/").json()["can_post"] is False
    # Only a group admin changes who may post; then everyone can.
    assert (
        mother.patch(
            f"/api/v1/messages/{group_id}/", {"admins_only": False}, format="json"
        ).status_code
        == 403
    )
    opened = admin.patch(f"/api/v1/messages/{group_id}/", {"admins_only": False}, format="json")
    assert opened.status_code == 200, opened.json()
    assert opened.json()["admins_only"] is False
    assert mother.get(f"/api/v1/messages/{group_id}/").json()["can_post"] is True
    said = mother.post(f"/api/v1/messages/{group_id}/", {"text": "Thanks"}, format="json")
    assert said.status_code == 201
    texts = [m["body"] for m in admin.get(f"/api/v1/messages/{group_id}/").json()["messages"]]
    assert any("let everyone in the group post" in t for t in texts)
    admin.patch(f"/api/v1/messages/{group_id}/", {"admins_only": True}, format="json")
    assert mother.get(f"/api/v1/messages/{group_id}/").json()["can_post"] is False
    assert (
        mother.post(
            "/api/v1/messages/", {"kind": "group", "name": "Parents", "members": []}, format="json"
        ).status_code
        == 403
    )
    left = mother.delete(f"/api/v1/messages/{group_id}/people/{people['mother'].public_id}/")
    assert left.status_code == 204
    assert mother.get(f"/api/v1/messages/{group_id}/").status_code == 404


def test_message_the_guardians_of_chosen_students(admin, people, member, sign_in, sms_outbox):
    """G4: "Message guardians" on the Students list opens the composer for those students'
    guardians only."""
    yaw = Student.objects.get(first_name="Yaw")
    chosen = [str(people["efua"].public_id), str(yaw.public_id)]
    estimate = admin.post(
        "/api/v1/announcements/estimate/",
        {"audience": "guardians", "students": chosen, "title": "Bus", "body": "Late today."},
        format="json",
    ).json()
    assert estimate["people"] == 2 and estimate["app"] == 1 and estimate["sms"] == 2
    before = len(sms_outbox)
    sent = admin.post(
        "/api/v1/announcements/",
        {
            "title": "Bus running late",
            "body": "The JHS bus will be 30 minutes late.",
            "audience": "guardians",
            "students": chosen,
            "channels": ["app", "sms"],
            "delivery": "now",
        },
        format="json",
    )
    assert sent.status_code == 201, sent.json()
    assert sent.json()["audience_tags"] == ["Guardians of 2 students"]
    assert sorted(sms_outbox[before].recipients) == ["+233207113020", "+233207113021"]
    # Not offered on the form (it starts from the Students list), and not for teachers.
    keys = [a["key"] for a in admin.get("/api/v1/announcements/options/").json()["audiences"]]
    assert "guardians" not in keys
    teacher = sign_in(people["teacher"])
    refused = teacher.post(
        "/api/v1/announcements/",
        {"title": "x", "body": "y", "audience": "guardians", "students": chosen, "delivery": "now"},
        format="json",
    )
    assert refused.status_code == 403

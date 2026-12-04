"""C1: the chat behaves like the chat apps people know. Ticks and privacy, edits and deletes
(kept in the audit log), reactions, replies and mentions, pins, forwarding, mute, archive,
quiet hours, message requests, reports, search, voice notes and pictures, link previews,
retention, and the live connection's typing indicator."""

import io
import time as clock
import uuid
from datetime import time, timedelta

import pytest
from asgiref.sync import async_to_sync
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from apps.access.models import SchoolAccount
from apps.audit.models import AuditEvent
from apps.communication import rules
from apps.communication.models import (
    Attachment,
    ChatMessage,
    ChatPreference,
    ChatSettings,
    Conversation,
    MessageReport,
    Participant,
)
from apps.communication.services import chat, chat_people, links, retention
from apps.notifications import events
from apps.notifications.models import Notification

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])


def _id(account) -> str:
    return str(SchoolAccount.objects.get(pk=account.pk).public_id)


@pytest.fixture
def staff_chat(messaging_on, admin, people, sign_in):
    """The admin (Ama Owusu) and Mr Mensah in a direct conversation (staff to staff: no
    request)."""
    teacher = sign_in(people["teacher"])
    started = admin.post(
        "/api/v1/messages/",
        {"kind": "direct", "to": _id(people["teacher"]), "text": "Morning, Kojo"},
        format="json",
    ).json()
    assert started["status"] == "accepted"
    return {"admin": admin, "teacher": teacher, "id": started["id"]}


@pytest.fixture
def group(messaging_on, admin, people, sign_in):
    made = admin.post(
        "/api/v1/messages/",
        {
            "kind": "group",
            "name": "JHS 1A",
            "members": [_id(people["teacher"]), _id(people["mother"])],
        },
        format="json",
    ).json()
    return {
        "id": made["id"],
        "admin": admin,
        "teacher": sign_in(people["teacher"]),
        "mother": sign_in(people["mother"]),
    }


def _last(client, conversation):
    return client.get(f"/api/v1/messages/{conversation}/").json()["messages"][-1]


# --- ticks and privacy --------------------------------------------------------------------------


def test_sent_delivered_and_read_ticks(staff_chat, people):
    admin, teacher, cid = staff_chat["admin"], staff_chat["teacher"], staff_chat["id"]
    assert _last(admin, cid)["receipt"]["state"] == "sent"
    teacher.get("/api/v1/notifications/counts/")  # the app is open: delivered
    assert _last(admin, cid)["receipt"]["state"] == "delivered"
    teacher.get(f"/api/v1/messages/{cid}/")  # opened: read
    assert _last(admin, cid)["receipt"] == {"state": "read", "read": 1, "of": 1}

    # Kojo keeps read receipts to himself: Ama's next message stops at delivered.
    teacher.put("/api/v1/messages/preferences/", {"read_receipts": False}, format="json")
    admin.post(f"/api/v1/messages/{cid}/", {"text": "Did you see the memo?"}, format="json")
    teacher.get(f"/api/v1/messages/{cid}/")
    assert _last(admin, cid)["receipt"]["state"] == "delivered"
    # ...and he no longer sees whether Ama read his.
    teacher.put("/api/v1/messages/preferences/", {"read_receipts": True}, format="json")
    staff_chat["teacher"].post(f"/api/v1/messages/{cid}/", {"text": "Yes"}, format="json")
    admin.get(f"/api/v1/messages/{cid}/")
    assert _last(teacher, cid)["receipt"]["state"] == "read"
    teacher.put("/api/v1/messages/preferences/", {"read_receipts": False}, format="json")
    assert _last(teacher, cid)["receipt"]["state"] == "delivered"


def test_read_by_n_of_m_in_groups(group, people):
    group["admin"].post(f"/api/v1/messages/{group['id']}/", {"text": "Hello all"}, format="json")
    group["teacher"].get(f"/api/v1/messages/{group['id']}/")
    receipt = _last(group["admin"], group["id"])["receipt"]
    assert receipt == {"state": "sent", "read": 1, "of": 2}
    group["mother"].get(f"/api/v1/messages/{group['id']}/")
    assert _last(group["admin"], group["id"])["receipt"]["state"] == "read"


def test_online_and_last_seen(staff_chat, school, people):
    admin, teacher, cid = staff_chat["admin"], staff_chat["teacher"], staff_chat["id"]
    teacher.get(f"/api/v1/messages/{cid}/")  # Kojo is here now
    presence = admin.get(f"/api/v1/messages/{cid}/presence/").json()["presence"]
    assert presence["online"] is True
    later = timezone.now() - timedelta(minutes=10)
    chat_people.seen(school.pk, people["teacher"].pk, now=later)
    presence = admin.get(f"/api/v1/messages/{cid}/presence/").json()["presence"]
    assert presence["online"] is False and presence["last_seen"]
    # Kojo hides his last seen: nothing shows. Hiding yours hides theirs too.
    teacher.put("/api/v1/messages/preferences/", {"last_seen": False}, format="json")
    assert admin.get(f"/api/v1/messages/{cid}/presence/").json()["presence"] is None
    teacher.put("/api/v1/messages/preferences/", {"last_seen": True}, format="json")
    admin.put("/api/v1/messages/preferences/", {"last_seen": False}, format="json")
    assert admin.get(f"/api/v1/messages/{cid}/presence/").json()["presence"] is None


# --- sending ------------------------------------------------------------------------------------


def test_a_retried_send_is_posted_once(staff_chat):
    admin, cid = staff_chat["admin"], staff_chat["id"]
    key = str(uuid.uuid4())
    first = admin.post(
        f"/api/v1/messages/{cid}/", {"text": "Once", "client_id": key}, format="json"
    ).json()
    again = admin.post(
        f"/api/v1/messages/{cid}/", {"text": "Once", "client_id": key}, format="json"
    ).json()
    assert first["id"] == again["id"] and first["client_id"] == key
    assert ChatMessage.objects.filter(body="Once").count() == 1


def test_reply_mentions_and_mute(group, people):
    gid = group["id"]
    first = (
        group["teacher"]
        .post(f"/api/v1/messages/{gid}/", {"text": "Who has the register?"}, format="json")
        .json()
    )
    # Ama (the mother) mutes the group: no notices, and it leaves her Messages badge...
    muted = (
        group["mother"]
        .patch(f"/api/v1/messages/{gid}/settings/", {"mute": "always"}, format="json")
        .json()
    )
    assert muted["muted"] is True
    Notification.objects.filter(recipient=people["mother"].user).update(read_at=timezone.now())
    group["admin"].post(f"/api/v1/messages/{gid}/", {"text": "Thanks all"}, format="json")
    assert not Notification.objects.filter(
        recipient=people["mother"].user, read_at__isnull=True
    ).exists()
    assert group["mother"].get("/api/v1/notifications/counts/").json()["messages"] == 0
    # ...but a mention still reaches her.
    reply = (
        group["admin"]
        .post(
            f"/api/v1/messages/{gid}/",
            {
                "text": "@Ama Boateng please check",
                "reply_to": first["id"],
                "mentions": [_id(people["mother"]), _id(people["other_parent"])],
            },
            format="json",
        )
        .json()
    )
    assert reply["reply_to"]["id"] == first["id"]
    assert reply["reply_to"]["sender"] == "Kojo Mensah"
    # Only people in the group can be mentioned.
    assert [m["full_name"] for m in reply["mentions"]] == ["Ama Boateng"]
    notice = Notification.objects.get(recipient=people["mother"].user, read_at__isnull=True)
    assert notice.title == "Ama Owusu mentioned you in JHS 1A"
    unmuted = (
        group["mother"]
        .patch(f"/api/v1/messages/{gid}/settings/", {"mute": "off"}, format="json")
        .json()
    )
    assert unmuted["muted"] is False


def test_archive(staff_chat):
    admin, teacher, cid = staff_chat["admin"], staff_chat["teacher"], staff_chat["id"]
    admin.patch(f"/api/v1/messages/{cid}/settings/", {"archived": True}, format="json")
    assert admin.get("/api/v1/messages/").json()["results"] == []
    archived = admin.get("/api/v1/messages/", {"tab": "archived"}).json()["results"]
    assert [c["id"] for c in archived] == [cid]
    teacher.post(f"/api/v1/messages/{cid}/", {"text": "Are you there?"}, format="json")
    assert [c["id"] for c in admin.get("/api/v1/messages/").json()["results"]] == [cid]
    unread = admin.get("/api/v1/messages/", {"tab": "unread"}).json()["results"]
    assert [c["id"] for c in unread] == [cid]


def test_quiet_hours_keep_the_phone_quiet_unless_the_office_writes(group, people, monkeypatch):
    from apps.communication.services import notify

    calls = []
    real = notify.notify

    def spy(*args, **kwargs):
        calls.append(kwargs.get("in_app_only"))
        return real(*args, **kwargs)

    monkeypatch.setattr(notify, "notify", spy)
    group["mother"].put(
        "/api/v1/messages/preferences/",
        {"quiet_start": "00:00", "quiet_end": "23:59"},
        format="json",
    )
    group["teacher"].post(f"/api/v1/messages/{group['id']}/", {"text": "Hi"}, format="json")
    assert True in calls  # Kojo isn't the office: the bell only for the mother
    calls.clear()
    Notification.objects.update(read_at=timezone.now())
    group["admin"].post(f"/api/v1/messages/{group['id']}/", {"text": "Notice"}, format="json")
    assert calls and not any(calls)  # the admin sees the whole school: it comes through


def test_quiet_hours_rules():
    assert rules.in_quiet_hours(time(22, 0), time(21, 0), time(6, 0))
    assert rules.in_quiet_hours(time(5, 59), time(21, 0), time(6, 0))
    assert not rules.in_quiet_hours(time(6, 0), time(21, 0), time(6, 0))
    assert rules.in_quiet_hours(time(13, 30), time(13, 0), time(14, 0))
    assert not rules.in_quiet_hours(time(12, 0), time(9, 0), time(9, 0))


# --- edit, delete, react, pin, forward ----------------------------------------------------------


def test_edit_for_15_minutes_and_the_audit_log_keeps_the_original(staff_chat):
    admin, teacher, cid = staff_chat["admin"], staff_chat["teacher"], staff_chat["id"]
    sent = _last(admin, cid)
    url = f"/api/v1/messages/{cid}/messages/{sent['id']}/"
    edited = admin.patch(url, {"text": "Morning, Kojo!"}, format="json").json()
    assert edited["body"] == "Morning, Kojo!" and edited["edited"] is True
    event = AuditEvent.objects.get(action="communication.message_edited")
    assert event.metadata["before"] == "Morning, Kojo"
    assert teacher.patch(url, {"text": "Hacked"}, format="json").status_code == 409
    ChatMessage.objects.filter(public_id=sent["id"]).update(
        created_at=timezone.now() - timedelta(minutes=16)
    )
    late = admin.patch(url, {"text": "Too late"}, format="json")
    assert late.status_code == 409 and late.json()["code"] == "edit_closed"


def test_delete_for_everyone(group, people):
    gid = group["id"]
    sent = (
        group["teacher"]
        .post(f"/api/v1/messages/{gid}/", {"text": "Wrong group, sorry"}, format="json")
        .json()
    )
    assert sent["can_delete"] is True
    url = f"/api/v1/messages/{gid}/messages/{sent['id']}/"
    assert group["mother"].delete(url).status_code == 409  # not hers
    assert group["teacher"].delete(url).status_code == 204
    gone = _last(group["mother"], gid)
    assert gone["deleted"] is True and gone["body"] == ""
    event = AuditEvent.objects.get(action="communication.message_deleted")
    assert event.metadata["body"] == "Wrong group, sorry"
    # After 24 hours only a group admin can remove a message.
    old = group["mother"].post(f"/api/v1/messages/{gid}/", {"text": "Hello"}, format="json")
    old = old.json()
    ChatMessage.objects.filter(public_id=old["id"]).update(
        created_at=timezone.now() - timedelta(hours=25)
    )
    url = f"/api/v1/messages/{gid}/messages/{old['id']}/"
    assert group["mother"].delete(url).json()["code"] == "delete_closed"
    assert group["admin"].delete(url).status_code == 204


def test_reactions(staff_chat):
    admin, teacher, cid = staff_chat["admin"], staff_chat["teacher"], staff_chat["id"]
    sent = _last(admin, cid)
    url = f"/api/v1/messages/{cid}/messages/{sent['id']}/reactions/"
    assert teacher.post(url, {"emoji": "👍"}, format="json").json()["emoji"] == "👍"
    assert admin.post(url, {"emoji": "👍"}, format="json").status_code == 200
    [thumbs] = _last(admin, cid)["reactions"]
    assert thumbs["count"] == 2 and thumbs["mine"] is True
    assert sorted(thumbs["people"]) == ["Ama Owusu", "Kojo Mensah"]
    assert teacher.post(url, {"emoji": "❤️"}, format="json").json()["emoji"] == "❤️"  # changed
    assert teacher.post(url, {"emoji": "❤️"}, format="json").json()["emoji"] is None  # off
    assert [r["emoji"] for r in _last(admin, cid)["reactions"]] == ["👍"]
    assert teacher.post(url, {"emoji": "🍕"}, format="json").status_code == 400


def test_pin(group):
    gid = group["id"]
    sent = (
        group["admin"]
        .post(f"/api/v1/messages/{gid}/", {"text": "PTA meeting on Friday"}, format="json")
        .json()
    )
    body = {"message": sent["id"]}
    refused = group["mother"].put(f"/api/v1/messages/{gid}/pin/", body, format="json")
    assert refused.status_code == 403
    pinned = group["admin"].put(f"/api/v1/messages/{gid}/pin/", body, format="json")
    assert pinned.status_code == 200
    thread = group["mother"].get(f"/api/v1/messages/{gid}/").json()
    assert thread["pinned"]["body"] == "PTA meeting on Friday"
    assert thread["messages"][-1]["body"] == "Ama Owusu pinned a message"


def test_forward(staff_chat, group):
    admin = staff_chat["admin"]
    sent = _last(admin, staff_chat["id"])
    url = f"/api/v1/messages/{staff_chat['id']}/messages/{sent['id']}/forward/"
    assert admin.post(url, {"to": [group["id"]]}, format="json").json() == {"sent": 1}
    forwarded = _last(admin, group["id"])
    assert forwarded["forwarded"] is True and forwarded["body"] == "Morning, Kojo"
    # Not into a conversation you aren't in.
    teacher_only = staff_chat["teacher"]
    url = f"/api/v1/messages/{group['id']}/messages/{forwarded['id']}/forward/"
    other = str(uuid.uuid4())
    assert teacher_only.post(url, {"to": [other]}, format="json").status_code == 404


# --- message requests ---------------------------------------------------------------------------


def test_message_requests_accept_and_decline(messaging_on, admin, people, sign_in):
    mother, teacher = sign_in(people["mother"]), sign_in(people["teacher"])
    started = mother.post(
        "/api/v1/messages/",
        {"kind": "direct", "to": _id(people["teacher"]), "text": "Hello sir"},
        format="json",
    ).json()
    assert started["status"] == "request"
    assert mother.get("/api/v1/messages/").json()["results"][0]["id"] == started["id"]
    declined = teacher.post(
        f"/api/v1/messages/{started['id']}/request/", {"accept": False}, format="json"
    ).json()
    assert declined["status"] == "declined"
    refused = mother.post(f"/api/v1/messages/{started['id']}/", {"text": "Sir?"}, format="json")
    assert refused.json()["code"] == "request_declined"
    assert mother.get(f"/api/v1/messages/{started['id']}/").json()["can_post"] is False
    assert teacher.get("/api/v1/messages/", {"tab": "requests"}).json()["results"] == []
    # The teacher can still start it himself: then it's an ordinary conversation.
    again = teacher.post(
        "/api/v1/messages/", {"kind": "direct", "to": _id(people["mother"])}, format="json"
    ).json()
    assert again["id"] == started["id"] and again["status"] == "accepted"
    # Staff to a parent never needs a request.
    office = admin.post(
        "/api/v1/messages/",
        {"kind": "direct", "to": _id(people["other_parent"]), "text": "Hello"},
        format="json",
    ).json()
    assert office["status"] == "accepted"


def test_office_hours_for_families(messaging_on, admin, people, sign_in):
    assert (
        sign_in(people["mother"])
        .put("/api/v1/messages/settings/", {"office_hours": "x"}, format="json")
        .status_code
        == 403
    )
    saved = admin.put(
        "/api/v1/messages/settings/",
        {"office_hours": "Mon–Fri, 7:30am–4pm", "retention_days": 365},
        format="json",
    ).json()
    assert saved["retention_days"] == 365
    assert (
        admin.put("/api/v1/messages/settings/", {"retention_days": 12}, format="json").status_code
        == 400
    )
    mother = sign_in(people["mother"])
    started = mother.post(
        "/api/v1/messages/", {"kind": "direct", "to": _id(people["teacher"])}, format="json"
    ).json()
    assert mother.get(f"/api/v1/messages/{started['id']}/").json()["office_hours"] == (
        "Mon–Fri, 7:30am–4pm"
    )
    teacher = sign_in(people["teacher"])
    assert teacher.get(f"/api/v1/messages/{started['id']}/").json()["office_hours"] == ""


# --- reports ------------------------------------------------------------------------------------


def test_report_a_message_to_the_office(group, people):
    gid = group["id"]
    sent = (
        group["teacher"]
        .post(f"/api/v1/messages/{gid}/", {"text": "Something unkind"}, format="json")
        .json()
    )
    url = f"/api/v1/messages/{gid}/messages/{sent['id']}/report/"
    made = group["mother"].post(url, {"reason": "bullying", "note": "Not OK"}, format="json")
    assert made.status_code == 201
    again = group["mother"].post(url, {"reason": "bullying"}, format="json")
    assert again.json()["code"] == "already_reported"
    assert Notification.objects.filter(event=events.MESSAGE_REPORTED).exists()
    assert group["teacher"].get("/api/v1/messages/reports/").status_code == 403
    reports = group["admin"].get("/api/v1/messages/reports/").json()["results"]
    assert reports[0]["body"] == "Something unkind" and reports[0]["reported_by"] == "Ama Boateng"
    detail = group["admin"].get(f"/api/v1/messages/reports/{reports[0]['id']}/").json()
    assert any(m["reported"] and m["body"] == "Something unkind" for m in detail["context"])
    # Retention never removes a message with an open report.
    ChatMessage.objects.filter(public_id=sent["id"]).update(
        created_at=timezone.now() - timedelta(days=800)
    )
    retention.purge()
    assert ChatMessage.objects.filter(public_id=sent["id"]).exists()
    reviewed = (
        group["admin"]
        .patch(f"/api/v1/messages/reports/{reports[0]['id']}/", {"action": "remove"}, format="json")
        .json()
    )
    assert reviewed["status"] == "removed" and reviewed["message_deleted"] is True
    assert AuditEvent.objects.filter(action="communication.message_report_reviewed").exists()
    assert group["admin"].get("/api/v1/messages/reports/").json()["results"] == []


# --- search -------------------------------------------------------------------------------------


def test_search(staff_chat, group):
    admin = staff_chat["admin"]
    admin.post(f"/api/v1/messages/{group['id']}/", {"text": "Sports day is Friday"}, format="json")
    found = admin.get(f"/api/v1/messages/{group['id']}/search/", {"q": "sports"}).json()
    assert [r["body"] for r in found["results"]] == ["Sports day is Friday"]
    everywhere = admin.get("/api/v1/messages/search/", {"q": "kojo"}).json()["results"]
    assert everywhere[0]["conversation"]["title"] == "Kojo Mensah"
    around = admin.get(f"/api/v1/messages/{group['id']}/", {"around": found["results"][0]["id"]})
    assert any(m["body"] == "Sports day is Friday" for m in around.json()["messages"])
    # The mother can't search a conversation she's not in.
    assert group["mother"].get(f"/api/v1/messages/{staff_chat['id']}/search/").status_code == 404


# --- voice notes and pictures -------------------------------------------------------------------


def _png() -> bytes:
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (1200, 800), (200, 30, 30)).save(out, format="PNG")
    return out.getvalue()


def test_voice_notes_and_pictures(staff_chat):
    admin, teacher, cid = staff_chat["admin"], staff_chat["teacher"], staff_chat["id"]
    webm = b"\x1a\x45\xdf\xa3" + b"\x00" * 2000
    voice = admin.post(
        "/api/v1/attachments/",
        {"file": SimpleUploadedFile("blob", webm, "audio/webm"), "kind": "voice", "duration": 42},
        format="multipart",
    ).json()
    assert voice["content_type"] == "audio/webm" and voice["duration"] == 42
    too_long = admin.post(
        "/api/v1/attachments/",
        {"file": SimpleUploadedFile("blob", webm, "audio/webm"), "kind": "voice", "duration": 200},
        format="multipart",
    )
    assert too_long.status_code == 400
    big = admin.post(
        "/api/v1/attachments/",
        {
            "file": SimpleUploadedFile("blob", webm + b"\x00" * 2_200_000, "audio/webm"),
            "kind": "voice",
            "duration": 30,
        },
        format="multipart",
    )
    assert big.json()["code"] == "file_too_big"
    # Not a voice note: audio isn't an ordinary attachment.
    plain = admin.post(
        "/api/v1/attachments/",
        {"file": SimpleUploadedFile("note.webm", webm, "audio/webm")},
        format="multipart",
    )
    assert plain.json()["code"] == "invalid_file"
    sent = admin.post(f"/api/v1/messages/{cid}/", {"attachment": voice["id"]}, format="json").json()
    played = teacher.get(f"/api/v1/messages/{cid}/messages/{sent['id']}/attachment/")
    assert played["Content-Type"] == "audio/webm" and played["Cache-Control"].startswith("private")
    listed = teacher.get("/api/v1/messages/").json()["results"][0]
    assert listed["last_message"] == "🎤 Voice note"

    picture = admin.post(
        "/api/v1/attachments/",
        {"file": SimpleUploadedFile("board.png", _png(), "image/png")},
        format="multipart",
    ).json()
    assert (picture["width"], picture["height"]) == (1200, 800)
    sent = admin.post(
        f"/api/v1/messages/{cid}/",
        {"attachment": picture["id"], "text": "The board"},
        format="json",
    ).json()
    thumb = teacher.get(f"/api/v1/messages/{cid}/messages/{sent['id']}/attachment/?size=thumb")
    assert thumb["Content-Type"] == "image/jpeg" and len(thumb.content) < 40_000
    stored = Attachment.objects.get(public_id=picture["id"])
    assert stored.thumbnail is not None


# --- link previews ------------------------------------------------------------------------------


def test_link_previews(staff_chat, monkeypatch):
    found = {"url": "", "title": "WAEC timetable", "description": "Dates", "site": "waec.org.gh"}
    monkeypatch.setattr(links, "fetch", lambda url: {**found, "url": url})
    admin, cid = staff_chat["admin"], staff_chat["id"]
    admin.post(
        f"/api/v1/messages/{cid}/",
        {"text": "See https://www.waecgh.org/timetable, thanks"},
        format="json",
    )
    preview = _last(admin, cid)["link_preview"]
    assert preview["title"] == "WAEC timetable"
    assert preview["url"] == "https://www.waecgh.org/timetable"


def test_link_previews_only_reach_public_addresses(monkeypatch):
    import socket

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", port))],
    )
    assert links.fetch("https://intranet.example/") is None
    with pytest.raises(links.Refused):
        links.resolve("metadata.internal", 80)
    with pytest.raises(links.Refused):
        links.check_url("http://example.com:6379/")
    assert rules.first_link("go to https://ges.gov.gh/news.") == "https://ges.gov.gh/news"


# --- retention ----------------------------------------------------------------------------------


def test_retention(staff_chat):
    cid = staff_chat["id"]
    conversation = Conversation.objects.get(public_id=cid)
    old = chat.system(conversation, "Old news")
    ChatMessage.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=731))
    loose = Attachment.objects.create(
        filename="x.pdf", content_type="application/pdf", size=4, content=b"%PDF"
    )
    Attachment.objects.filter(pk=loose.pk).update(created_at=timezone.now() - timedelta(days=731))
    settings = ChatSettings.current()
    settings.retention_days = 0
    settings.save()
    assert retention.purge()["messages"] == 0  # keep everything
    settings.retention_days = 730
    settings.save()
    removed = retention.purge()
    assert removed["messages"] == 1 and removed["files"] == 1
    assert ChatMessage.objects.filter(conversation=conversation).count() == 1  # "Morning, Kojo"


# --- typing (the live connection) ---------------------------------------------------------------


def test_typing_reaches_the_others_in_the_conversation(staff_chat, school, people, member):
    from channels.layers import get_channel_layer

    from apps.live import chat as live_chat
    from apps.live import push
    from apps.live.consumers import LiveConsumer
    from apps.live.tickets import Holder

    conversation = Conversation.objects.get(public_id=staff_chat["id"])
    holder = Holder(school.pk, people["teacher"].pk)
    assert live_chat.typing_targets(holder, str(conversation.public_id)) == [
        Participant.objects.exclude(account=people["teacher"])
        .get(conversation=conversation)
        .account_id
    ]
    outsider = member("teacher", name="Not In It")
    assert live_chat.typing_targets(Holder(school.pk, outsider.pk), staff_chat["id"]) is None
    assert live_chat.typing_targets(holder, "not-a-uuid") is None

    layer = get_channel_layer()
    admin_pk = SchoolAccount.objects.get(user__full_name="Ama Owusu").pk
    channel = async_to_sync(layer.new_channel)()
    async_to_sync(layer.group_add)(push.group(school.pk, admin_pk), channel)

    consumer = LiveConsumer()
    consumer.channel_layer = layer
    consumer.holder = holder
    consumer.me = {"id": _id(people["teacher"]), "name": "Kojo Mensah"}
    # Membership was checked above (typing_targets); the consumer keeps it for a minute.
    consumer.typing_sent = {}
    consumer.members = {staff_chat["id"]: (clock.monotonic(), [admin_pk])}

    async def go():
        await consumer.typing(staff_chat["id"])
        await consumer.typing(staff_chat["id"])  # too soon: dropped
        return await layer.receive(channel)

    got = async_to_sync(go)()["data"]
    assert got == {
        "kind": "typing",
        "conversation": staff_chat["id"],
        "person": {"id": _id(people["teacher"]), "name": "Kojo Mensah"},
    }
    assert ChatPreference.objects.filter(account=people["teacher"]).count() <= 1
    assert MessageReport.objects.count() == 0

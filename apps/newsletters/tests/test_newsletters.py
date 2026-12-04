"""A school's newsletters against the test school database: writing and previewing, who
it reaches, sending (copies, unsubscribe headers), unsubscribing, Resend's webhooks and the
stats, scheduling, tests and pictures."""

import base64
import hashlib
import hmac
import json
import time
import uuid
from datetime import date, timedelta
from io import BytesIO

import pytest
from django.conf import settings
from django.core import mail
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.utils import timezone

from apps.core.errors import Conflict
from apps.newsletters import services, unsubscribe
from apps.newsletters.models import Newsletter, NewsletterRecipient, Unsubscribe
from apps.people.models import Enrollment, Guardian, Staff, Student, StudentGuardian

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])

API = "/api/v1/newsletters"
CONTENT = [
    {"type": "heading", "text": "End of term"},
    {
        "type": "text",
        "text": "Thank you, **families**. See [the calendar](https://northbridge.example.test/calendar).",
    },
    {"type": "button", "label": "Open the app", "url": "https://northbridge.example.test/"},
]


@pytest.fixture
def setup(school, classes, year, member):
    cache.clear()
    mail.outbox.clear()
    admin = member("school_admin", name="Ama Owusu")
    teacher = member("teacher", name="Kojo Asare")
    Staff.objects.create(staff_id="ST-10", first_name="Kojo", last_name="Asare", account=teacher)
    Staff.objects.create(
        staff_id="ST-11", first_name="Yaw", last_name="Darko", email="yaw@staff.test"
    )
    students = {}
    for i, (first, klass) in enumerate([("Efua", "JHS 1A"), ("Kofi", "Primary 5A")], start=1):
        student = Student.objects.create(
            admission_number=f"NB-2026-00{i}",
            first_name=first,
            last_name="Boateng",
            gender="female",
            date_of_birth=date(2012, 1, i),
            admission_date=year.starts_on,
        )
        Enrollment.objects.create(
            student=student, year=year, school_class=classes[klass], enrolled_on=year.starts_on
        )
        students[first] = student
    efua_mum = Guardian.objects.create(
        full_name="Akosua Boateng", phone="+233244111222", email="akosua@family.test"
    )
    kofi_dad = Guardian.objects.create(
        full_name="Kwame Boateng", phone="+233244111333", email="kwame@family.test"
    )
    no_email = Guardian.objects.create(full_name="Esi Boateng", phone="+233244111444")
    StudentGuardian.objects.create(student=students["Efua"], guardian=efua_mum, is_primary=True)
    StudentGuardian.objects.create(student=students["Kofi"], guardian=kofi_dad, is_primary=True)
    StudentGuardian.objects.create(student=students["Kofi"], guardian=no_email)
    return {"admin": admin, "teacher": teacher, "classes": classes}


def _draft(client, **extra):
    body = {
        "title": "December newsletter",
        "subject": "Term 1 at Northbridge",
        "preheader": "Dates, photos and thanks",
        "blocks": CONTENT,
        "audience": {"parents": True},
        **extra,
    }
    response = client.post(f"{API}/", body, format="json")
    assert response.status_code == 201, response.json()
    return response.json()


def _signed(payload: dict) -> tuple[bytes, dict]:
    body = json.dumps(payload).encode()
    event_id, stamp = f"msg_{uuid.uuid4().hex}", str(int(time.time()))
    key = base64.b64decode(settings.RESEND_WEBHOOK_SECRET.removeprefix("whsec_"))
    signature = base64.b64encode(
        hmac.new(key, f"{event_id}.{stamp}.".encode() + body, hashlib.sha256).digest()
    ).decode()
    return body, {
        "HTTP_SVIX_ID": event_id,
        "HTTP_SVIX_TIMESTAMP": stamp,
        "HTTP_SVIX_SIGNATURE": f"v1,{signature}",
    }


def _hook(kind: str, person: NewsletterRecipient, **data):
    body, headers = _signed(
        {
            "type": kind,
            "created_at": timezone.now().isoformat(),
            "data": {
                "email_id": person.message_id,
                "tags": {"kd_scope": f"s{settings.TEST_SCHOOL_PK}"},
                **data,
            },
        }
    )
    client = Client(HTTP_HOST="api.example.test")
    return (
        client.post(f"{API}/resend/webhook/", body, content_type="application/json", **headers),
        body,
        headers,
    )


def test_writing_previewing_and_who_it_reaches(setup, sign_in):
    admin = sign_in(setup["admin"])
    options = admin.get(f"{API}/options/").json()
    assert options["sending_on"] is True and options["may_send"] is True
    assert {level["name"] for level in options["levels"]} == {"Primary 5", "JHS 1"}

    draft = _draft(admin)
    assert draft["status"] == "draft" and draft["audience_tags"] == ["All parents"]
    assert draft["editable"] is True

    preview = admin.post(
        f"{API}/preview/",
        {"subject": "Hi", "blocks": [{"type": "text", "text": "<script>x</script> **Bold**"}]},
        format="json",
    ).json()
    assert "&lt;script&gt;" in preview["html"] and "<strong>Bold</strong>" in preview["html"]
    assert "Northbridge Academy" in preview["html"] and "news@news.example.test" in preview["from"]

    every_parent = admin.post(
        f"{API}/estimate/", {"audience": {"parents": True}}, format="json"
    ).json()
    assert every_parent["people"] == 2 and every_parent["parents"] == 2  # Esi has no email
    jhs = admin.post(
        f"{API}/estimate/",
        {
            "audience": {
                "parents": True,
                "staff": True,
                "levels": [str(setup["classes"]["JHS 1A"].level.public_id)],
            }
        },
        format="json",
    ).json()
    assert jhs["parents"] == 1 and jhs["staff"] == 3  # Ama, Kojo (accounts) and Yaw

    teacher = sign_in(setup["teacher"])
    assert teacher.get(f"{API}/").status_code == 403


def test_sending_unsubscribing_and_the_stats(setup, sign_in):
    admin = sign_in(setup["admin"])
    draft = _draft(admin)
    assert admin.post(f"{API}/{draft['id']}/send/").json()["status"] == "sending"
    sent = admin.get(f"{API}/{draft['id']}/").json()  # the job ran after the request
    assert sent["status"] == "sent" and sent["recipient_count"] == 2
    assert sent["stats"]["sent"] == 2
    copies = {m.to[0]: m for m in mail.outbox}
    assert set(copies) == {"akosua@family.test", "kwame@family.test"}
    copy = copies["akosua@family.test"]
    assert copy.subject == "Term 1 at Northbridge"
    assert copy.from_email == "Northbridge Academy <news@news.example.test>"
    link = copy.extra_headers["List-Unsubscribe"].strip("<>")
    assert copy.extra_headers["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert link.startswith("https://api.example.test/api/v1/newsletters/unsubscribe/")
    html = copy.alternatives[0][0]
    assert link in html and "parent or guardian at Northbridge Academy" in html
    assert (
        copies["kwame@family.test"].extra_headers["List-Unsubscribe"]
        != copy.extra_headers["List-Unsubscribe"]
    )

    # A sent newsletter can't change; a copy can.
    assert admin.put(f"{API}/{draft['id']}/", {"title": "X"}, format="json").status_code == 409
    again = admin.post(f"{API}/{draft['id']}/duplicate/").json()
    assert again["status"] == "draft" and again["title"] == "Copy of December newsletter"

    # Unsubscribing: the page asks first; the button and the mail app's one-click both work.
    path = link.removeprefix("https://api.example.test")
    public = Client(HTTP_HOST="api.example.test")
    page = public.get(path)
    assert page.status_code == 200 and b"Unsubscribe from Northbridge Academy" in page.content
    assert not Unsubscribe.objects.exists()
    done = public.post(path, {"action": "leave"})
    assert b"unsubscribed" in done.content
    assert Unsubscribe.objects.get().email == "akosua@family.test"
    public.post(path, {"action": "return"})
    assert not Unsubscribe.objects.exists()
    assert public.post(path, {"List-Unsubscribe": "One-Click"}).content == b"Unsubscribed."
    assert public.get(path.replace("unsubscribe/", "unsubscribe/x")).status_code == 404

    # The next newsletter skips her.
    mail.outbox.clear()
    admin.post(f"{API}/{again['id']}/send/")
    assert [m.to[0] for m in mail.outbox] == ["kwame@family.test"]
    skipped = NewsletterRecipient.objects.get(
        newsletter__public_id=again["id"], email="akosua@family.test"
    )
    assert skipped.status == "skipped"

    # Resend's webhooks fill in the stats.
    kwame = NewsletterRecipient.objects.get(
        newsletter__public_id=draft["id"], email="kwame@family.test"
    )
    response, body, headers = _hook("email.delivered", kwame)
    assert response.json()["result"] == "updated"
    _hook("email.opened", kwame)
    _hook("email.clicked", kwame, click={"link": "https://northbridge.example.test/calendar"})
    _hook(
        "email.clicked",
        kwame,
        click={"link": "https://api.example.test/api/v1/newsletters/unsubscribe/abc/"},
    )
    replay = Client(HTTP_HOST="api.example.test").post(
        f"{API}/resend/webhook/", body, content_type="application/json", **headers
    )
    assert replay.json()["result"] == "seen"  # Resend's retry counts once
    stats = admin.get(f"{API}/{draft['id']}/").json()
    assert stats["stats"]["delivered"] == 1 and stats["stats"]["opened"] == 1
    assert stats["stats"]["clicked"] == 1 and stats["stats"]["unsubscribed"] == 1
    assert stats["top_links"] == [{"url": "https://northbridge.example.test/calendar", "clicks": 1}]
    opened = admin.get(f"{API}/{draft['id']}/recipients/", {"status": "opened"}).json()
    assert [r["email"] for r in opened["results"]] == ["kwame@family.test"]

    _hook("email.complained", kwame)
    assert Unsubscribe.objects.get(email="kwame@family.test").reason == "complained"

    forged = Client(HTTP_HOST="api.example.test").post(
        f"{API}/resend/webhook/",
        body,
        content_type="application/json",
        HTTP_SVIX_ID="x",
        HTTP_SVIX_TIMESTAMP=str(int(time.time())),
        HTTP_SVIX_SIGNATURE="v1,bad",
    )
    assert forged.status_code == 401
    other, other_headers = _signed(
        {"type": "email.delivered", "data": {"email_id": "z", "tags": {}}}
    )
    ignored = Client(HTTP_HOST="api.example.test").post(
        f"{API}/resend/webhook/", other, content_type="application/json", **other_headers
    )
    assert ignored.json()["result"] == "not a newsletter"

    listed = admin.get(f"{API}/unsubscribed/").json()
    assert {u["email"] for u in listed["results"]} == {"kwame@family.test", "akosua@family.test"}
    assert (
        admin.delete(
            f"{API}/unsubscribed/", {"email": "kwame@family.test"}, format="json"
        ).status_code
        == 204
    )


def test_scheduling_tests_and_checks(setup, sign_in, school):
    admin = sign_in(setup["admin"])
    empty = admin.post(f"{API}/", {"title": "Empty"}, format="json").json()
    refused = admin.post(f"{API}/{empty['id']}/send/").json()
    assert refused["code"] == "validation_error" and "subject" in refused

    draft = _draft(admin, audience={"staff": True})
    test = admin.post(f"{API}/{draft['id']}/test/", {"to": ["me@test.example"]}, format="json")
    assert test.json() == {"sent_to": ["me@test.example"]}
    assert mail.outbox[-1].subject == "[Test] Term 1 at Northbridge"
    assert not NewsletterRecipient.objects.exists()  # tests aren't counted
    too_many = admin.post(
        f"{API}/{draft['id']}/test/", {"to": [f"{n}@x.test" for n in range(6)]}, format="json"
    )
    assert too_many.status_code == 400

    soon = (timezone.now() + timedelta(seconds=30)).isoformat()
    assert (
        admin.post(
            f"{API}/{draft['id']}/schedule/", {"scheduled_for": soon}, format="json"
        ).status_code
        == 400
    )
    later = timezone.now() + timedelta(hours=2)
    scheduled = admin.post(
        f"{API}/{draft['id']}/schedule/", {"scheduled_for": later.isoformat()}, format="json"
    ).json()
    assert scheduled["status"] == "scheduled"
    assert services.send_due(school, now=timezone.now()) == 0
    mail.outbox.clear()
    with TestCase.captureOnCommitCallbacks(using=ALIAS, execute=True):
        assert services.send_due(school, now=later + timedelta(minutes=1)) == 1
    assert Newsletter.objects.get(public_id=draft["id"]).status == "sent"
    assert {m.to[0] for m in mail.outbox} == {
        "yaw@staff.test",
        setup["admin"].user.email,
        setup["teacher"].user.email,
    }

    with pytest.raises(Conflict):
        services.schedule(
            Newsletter.objects.get(public_id=draft["id"]), later, school=school, user=None
        )


def test_pictures(setup, sign_in, settings, tmp_path):
    from PIL import Image

    settings.DOCUMENTS_STORAGE = "file"
    settings.DOCUMENTS_DIR = str(tmp_path)
    admin = sign_in(setup["admin"])
    raw = BytesIO()
    Image.new("RGB", (2400, 1200), "#123B2A").save(raw, "JPEG")
    upload = SimpleUploadedFile("photo.jpg", raw.getvalue(), content_type="image/jpeg")
    image = admin.post(f"{API}/images/", {"file": upload}, format="multipart").json()
    assert image["width"] == 1200 and image["height"] == 600
    assert image["url"].startswith(
        f"https://api.example.test/api/v1/newsletters/images/s{settings.TEST_SCHOOL_PK}/"
    )
    got = Client(HTTP_HOST="api.example.test").get(
        image["url"].removeprefix("https://api.example.test")
    )
    assert got.status_code == 200 and got["Content-Type"] == "image/jpeg"
    assert "immutable" in got["Cache-Control"]

    draft = _draft(admin, blocks=[{"type": "image", "image": image["id"], "alt": "Sports day"}])
    assert draft["images"][image["id"]]["width"] == 1200
    bad = admin.post(
        f"{API}/images/", {"file": SimpleUploadedFile("x.png", b"nope")}, format="multipart"
    )
    assert bad.json()["code"] == "invalid_file"


def test_tokens_name_their_database():
    value = unsubscribe.token(9001, 5)
    assert unsubscribe.read(value) == {"s": 9001, "r": 5}
    assert unsubscribe.read(value + "x") is None

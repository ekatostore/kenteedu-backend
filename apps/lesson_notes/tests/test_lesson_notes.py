"""Lesson notes against the test school database: writing and submitting, who reviews,
sending back, copying, the week overview, lateness, reminders, and the new permission."""

from datetime import date, datetime, timedelta

import pytest
from django.utils import timezone

from apps.academics.models import ClassSubject, Department, Subject
from apps.access.models import Role
from apps.access.permissions import ADDED_LATER
from apps.lesson_notes import services
from apps.lesson_notes.models import LessonNote, LessonNoteSettings
from apps.notifications.models import Notification
from apps.people.models import Staff

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])

API = "/api/v1/lesson-notes"
WEEK = date(2026, 11, 30)  # a Monday in Term 1 (8 Sep – 18 Dec 2026)


@pytest.fixture
def setup(classes, year, member):
    """JHS 1A: Maths (Mr Mensah, Maths department, head Mrs Asante) and English (Ms Ofori,
    no department). Mrs Asante teaches Maths in Primary 5A."""
    accounts = {
        "Mensah": member("teacher", name="Kojo Mensah"),
        "Ofori": member("teacher", name="Adwoa Ofori"),
        "Asante": member("teacher", name="Grace Asante"),
    }
    staff = {
        name: Staff.objects.create(
            staff_id=f"ST-{i}",
            first_name=account.user.full_name.split()[0],
            last_name=name,
            phone=f"+23324400000{i}",
            account=account,
        )
        for i, (name, account) in enumerate(accounts.items(), start=1)
    }
    maths_department = Department.objects.create(name="Mathematics", head=accounts["Asante"])
    subjects = {
        "MTH": Subject.objects.create(code="MTH", name="Mathematics", department=maths_department),
        "ENG": Subject.objects.create(code="ENG", name="English Language"),
    }
    jhs, p5 = classes["JHS 1A"], classes["Primary 5A"]
    ClassSubject.objects.create(school_class=jhs, subject=subjects["MTH"], teacher=staff["Mensah"])
    ClassSubject.objects.create(school_class=jhs, subject=subjects["ENG"], teacher=staff["Ofori"])
    ClassSubject.objects.create(school_class=p5, subject=subjects["MTH"], teacher=staff["Asante"])
    return {"accounts": accounts, "subjects": subjects, "jhs": jhs, "p5": p5}


@pytest.fixture
def admin(member, sign_in):
    return sign_in(member("school_admin", name="Ama Owusu"))


def _body(setup, code="MTH", week=WEEK, **values):
    return {
        "week_starting": week.isoformat(),
        "subject": str(setup["subjects"][code].public_id),
        "classes": [str(setup["jhs"].public_id)],
        **values,
    }


COMPLETE = {
    "strand": "Number",
    "sub_strand": "Fractions",
    "content_standard": "B7.1.3.1 Demonstrate understanding of fractions.",
    "indicators": "B7.1.3.1.1 Add and subtract fractions.",
    "performance_indicators": "Learners can add fractions with unlike denominators.",
    "materials": "Fraction charts, paper strips",
    "lessons": [
        {
            "date": "2026-11-30",
            "duration": "70 minutes",
            "starter": "Folding paper strips into halves and quarters.",
            "main": "Finding common denominators in pairs.",
            "reflection": "Learners explain their answers.",
            "assessment": "Exercise 3.2, questions 1–5",
        }
    ],
}


def _bells(account):
    return list(Notification.objects.filter(recipient=account.user).order_by("created_at"))


def test_a_teacher_writes_submits_and_the_head_of_department_approves(setup, sign_in):
    mensah = sign_in(setup["accounts"]["Mensah"])
    options = mensah.get(f"{API}/options/").json()
    assert options["can_write"] is True
    assert options["is_reviewer"] is False
    assert [t["subject"]["name"] for t in options["teaching"]] == ["Mathematics"]
    assert options["settings"]["due_day"] == "Friday"
    assert {"number": 13, "starts_on": "2026-11-30"}.items() <= next(
        w for w in options["weeks"] if w["starts_on"] == "2026-11-30"
    ).items()

    made = mensah.post(f"{API}/", _body(setup, strand="Number"), format="json")
    assert made.status_code == 201, made.json()
    note = made.json()
    assert note["status"] == "draft"
    assert note["week"]["number"] == 13
    assert note["due_on"] == "2026-11-27"  # the Friday before
    assert set(note["missing"]) == {"content_standard", "indicators", "lessons"}

    early = mensah.post(f"{API}/{note['id']}/submit/")
    assert early.status_code == 400
    assert early.json()["code"] == "incomplete"

    saved = mensah.patch(f"{API}/{note['id']}/", COMPLETE, format="json")
    assert saved.status_code == 200, saved.json()
    assert saved.json()["missing"] == {}
    assert saved.json()["lessons"][0]["main"].startswith("Finding")

    submitted = mensah.post(f"{API}/{note['id']}/submit/").json()
    assert submitted["status"] == "submitted"
    assert submitted["can_edit"] is False
    assert mensah.patch(f"{API}/{note['id']}/", {"strand": "X"}, format="json").status_code == 409

    # Mrs Asante heads Maths: she's told, and it's in her review list.
    bell = _bells(setup["accounts"]["Asante"])[-1]
    assert bell.link == f"/lesson-notes/{note['id']}"
    assert "Mathematics, JHS 1A" in bell.title
    asante = sign_in(setup["accounts"]["Asante"])
    queue = asante.get(f"{API}/", {"view": "review", "status": "submitted"}).json()
    assert [n["id"] for n in queue["results"]] == [note["id"]]
    assert queue["results"][0]["can_review"] is True

    # Another teacher can't open it.
    ofori = sign_in(setup["accounts"]["Ofori"])
    assert ofori.get(f"{API}/{note['id']}/").status_code == 404

    approved = asante.post(f"{API}/{note['id']}/approve/", {"comment": "Good"}, format="json")
    assert approved.status_code == 200, approved.json()
    assert approved.json()["status"] == "approved"
    assert approved.json()["reviewed_by"] == "Grace Asante"
    told = _bells(setup["accounts"]["Mensah"])[-1]
    assert told.title == "Lesson note approved · Mathematics"
    assert "Good" in told.body


def test_admins_review_subjects_without_a_head_and_send_notes_back(setup, admin, sign_in):
    ofori = sign_in(setup["accounts"]["Ofori"])
    note = ofori.post(f"{API}/", _body(setup, "ENG", **COMPLETE), format="json").json()
    # Drafts are the teacher's own.
    assert admin.get(f"{API}/{note['id']}/").status_code == 404
    ofori.post(f"{API}/{note['id']}/submit/")

    # English has no department: admins review it, not the Maths head.
    asante = sign_in(setup["accounts"]["Asante"])
    assert asante.get(f"{API}/{note['id']}/").status_code == 404
    assert admin.get(f"{API}/{note['id']}/").json()["can_review"] is True
    # Nobody reviews their own note.
    assert ofori.post(f"{API}/{note['id']}/approve/").status_code == 403

    blank = admin.post(f"{API}/{note['id']}/return/", {"comment": " "}, format="json")
    assert blank.status_code == 400
    back = admin.post(
        f"{API}/{note['id']}/return/", {"comment": "Add the TLMs for day 2."}, format="json"
    )
    assert back.json()["status"] == "returned"
    assert (
        _bells(setup["accounts"]["Ofori"])[-1].title == "Lesson note sent back · English Language"
    )

    again = ofori.patch(f"{API}/{note['id']}/", {"materials": "Flash cards"}, format="json")
    assert again.status_code == 200
    assert again.json()["review_comment"] == "Add the TLMs for day 2."
    assert ofori.post(f"{API}/{note['id']}/submit/").json()["status"] == "submitted"
    assert admin.post(f"{API}/{note['id']}/approve/").json()["status"] == "approved"
    # An approved note can still be sent back if something's wrong.
    assert (
        admin.post(f"{API}/{note['id']}/return/", {"comment": "Wrong week"}, format="json").json()[
            "status"
        ]
        == "returned"
    )


def test_only_what_they_teach_one_note_per_week_and_drafts_can_be_deleted(setup, sign_in):
    mensah = sign_in(setup["accounts"]["Mensah"])
    assert mensah.post(f"{API}/", _body(setup, "ENG"), format="json").status_code == 403
    other_class = _body(setup, classes=[str(setup["p5"].public_id)])
    assert mensah.post(f"{API}/", other_class, format="json").status_code == 403
    outside = mensah.post(
        f"{API}/", _body(setup, week=date(2027, 2, 1)), format="json"
    )  # not in a term
    assert outside.status_code == 400

    bad_day = _body(setup, lessons=[{"date": "2026-12-09", "main": "x"}])
    assert mensah.post(f"{API}/", bad_day, format="json").status_code == 400

    note = mensah.post(f"{API}/", _body(setup), format="json").json()
    twice = mensah.post(f"{API}/", _body(setup), format="json")
    assert twice.status_code == 409
    assert twice.json()["code"] == "duplicate"

    assert mensah.delete(f"{API}/{note['id']}/").status_code == 204
    kept = mensah.post(f"{API}/", _body(setup, **COMPLETE), format="json").json()
    mensah.post(f"{API}/{kept['id']}/submit/")
    assert mensah.delete(f"{API}/{kept['id']}/").status_code == 409


def test_copy_a_note_to_the_next_week(setup, sign_in):
    mensah = sign_in(setup["accounts"]["Mensah"])
    note = mensah.post(f"{API}/", _body(setup, **COMPLETE), format="json").json()
    mensah.post(f"{API}/{note['id']}/submit/")
    copied = mensah.post(
        f"{API}/{note['id']}/copy/", {"week_starting": "2026-12-09"}, format="json"
    )
    assert copied.status_code == 201, copied.json()
    fresh = copied.json()
    assert fresh["status"] == "draft"
    assert fresh["week"]["starts_on"] == "2026-12-07"  # its Monday
    assert fresh["strand"] == "Number"
    assert fresh["lessons"][0]["date"] == ""
    assert fresh["lessons"][0]["main"] == COMPLETE["lessons"][0]["main"]


def test_the_week_overview_for_admins_and_heads_of_department(setup, admin, sign_in):
    mensah = sign_in(setup["accounts"]["Mensah"])
    note = mensah.post(f"{API}/", _body(setup, **COMPLETE), format="json").json()
    mensah.post(f"{API}/{note['id']}/submit/")
    ofori = sign_in(setup["accounts"]["Ofori"])
    ofori.post(f"{API}/", _body(setup, "ENG"), format="json")  # a draft: still missing

    whole = admin.get(f"{API}/overview/", {"week": WEEK.isoformat()}).json()
    rows = {(r["teacher"]["full_name"], r["subject"]["name"]): r for r in whole["results"]}
    assert rows[("Kojo Mensah", "Mathematics")]["status"] == "submitted"
    assert rows[("Kojo Mensah", "Mathematics")]["note"] == note["id"]
    assert rows[("Adwoa Ofori", "English Language")]["status"] == "missing"
    assert rows[("Grace Asante", "Mathematics")]["status"] == "missing"
    assert whole["counts"] == {"approved": 0, "submitted": 1, "returned": 0, "missing": 2}
    assert whole["week"]["number"] == 13

    asante = sign_in(setup["accounts"]["Asante"])
    hers = asante.get(f"{API}/overview/", {"week": WEEK.isoformat()}).json()["results"]
    assert {r["subject"]["name"] for r in hers} == {"Mathematics"}
    assert mensah.get(f"{API}/overview/", {"week": WEEK.isoformat()}).status_code == 403


def test_late_notes_and_the_due_day_reminder(setup, school):
    mensah, ofori = setup["accounts"]["Mensah"], setup["accounts"]["Ofori"]
    week = date(2026, 12, 7)
    term = services.term_of(week)
    data = {
        **{k: v for k, v in COMPLETE.items() if k != "lessons"},
        "lessons": [{"main": "Ratio"}],
        "week_starting": week,
        "subject": setup["subjects"]["MTH"],
        "classes": [setup["jhs"]],
    }
    note = services.create(mensah, term, data)
    on_time = timezone.make_aware(datetime(2026, 12, 4, 15, 0))
    services.submit(mensah, note, now=on_time)
    assert note.submitted_late is False

    friday = date(2026, 12, 4)
    assert services.due_reminders(school, today=friday - timedelta(days=1)) == 0  # not Friday
    assert services.due_reminders(school, today=friday) == 2  # Ms Ofori and Mrs Asante
    assert not [b for b in _bells(mensah) if b.title == "Lesson notes due today"]
    reminder = [b for b in _bells(ofori) if b.title == "Lesson notes due today"]
    assert len(reminder) == 1
    assert reminder[0].body == "English Language · week 14 (7 Dec)"
    services.due_reminders(school, today=friday)  # the same day again: no second bell
    assert len([b for b in _bells(ofori) if b.title == "Lesson notes due today"]) == 1

    english = services.create(ofori, term, {**data, "subject": setup["subjects"]["ENG"]})
    services.submit(ofori, english, now=timezone.make_aware(datetime(2026, 12, 7, 8, 0)))
    assert english.submitted_late is True

    LessonNoteSettings.objects.update(reminders=False)
    assert services.due_reminders(school, today=date(2026, 12, 11)) == 0


def test_default_roles_are_offered_lesson_notes_once(setup):
    teacher = Role.objects.get(key="teacher")
    assert teacher.permissions["lesson_notes"] == ["view", "create", "edit", "delete"]
    # A school from before lesson notes: the module is added once.
    teacher.permissions.pop("lesson_notes")
    teacher.offered = []
    teacher.save()
    Role.ensure_defaults()
    teacher.refresh_from_db()
    assert teacher.permissions["lesson_notes"] == ["view", "create", "edit", "delete"]
    assert teacher.offered == list(ADDED_LATER)
    # The School Admin takes it away again: it stays away.
    teacher.permissions.pop("lesson_notes")
    teacher.save()
    Role.ensure_defaults()
    teacher.refresh_from_db()
    assert "lesson_notes" not in teacher.permissions


def test_status_values_are_stable():
    assert [c for c, _ in LessonNote.Status.choices] == [
        "draft",
        "submitted",
        "approved",
        "returned",
    ]

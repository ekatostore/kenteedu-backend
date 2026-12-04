"""Timetable API against the test school database: the school day, building a class's week
(placing, clashes, swapping, auto-fill), publishing versions, teacher view and today."""

from datetime import datetime

import pytest
from django.utils import timezone

from apps.academics.models import ClassSubject, Subject
from apps.people.models import Staff
from apps.timetable import services
from apps.timetable.models import Lesson, Period, Timetable

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])

API = "/api/v1/timetable"


@pytest.fixture
def admin(member, sign_in):
    return sign_in(member("school_admin", name="Ama Owusu"))


@pytest.fixture
def teachers(school):
    return {
        name: Staff.objects.create(
            staff_id=f"ST-{i:03d}", first_name=first, last_name=name, phone=f"+23324400000{i}"
        )
        for i, (first, name) in enumerate([("Kojo", "Mensah"), ("Ama", "Ofori")], start=1)
    }


@pytest.fixture
def subjects(classes, teachers):
    """JHS 1A: Maths (Mensah, 5 a week), English (Ofori, 4), French (no teacher, 2).
    Primary 5A: Maths with Mensah too, so the two classes can clash."""
    made = {}
    for code, name, periods in [
        ("MTH", "Mathematics", 5),
        ("ENG", "English", 4),
        ("FRE", "French", 2),
    ]:
        made[code] = Subject.objects.create(code=code, name=name, periods_per_week=periods)
    jhs = classes["JHS 1A"]
    rows = {
        "MTH": ClassSubject.objects.create(
            school_class=jhs, subject=made["MTH"], teacher=teachers["Mensah"], periods_per_week=5
        ),
        "ENG": ClassSubject.objects.create(
            school_class=jhs, subject=made["ENG"], teacher=teachers["Ofori"], periods_per_week=4
        ),
        "FRE": ClassSubject.objects.create(
            school_class=jhs, subject=made["FRE"], periods_per_week=2
        ),
        "P5_MTH": ClassSubject.objects.create(
            school_class=classes["Primary 5A"],
            subject=made["MTH"],
            teacher=teachers["Mensah"],
            periods_per_week=5,
        ),
    }
    return rows


def _periods():
    services.school_day()
    return list(Period.objects.filter(kind="lesson"))


def _place(client, school_class, assignment, day, period, **extra):
    return client.post(
        f"{API}/classes/{school_class.public_id}/lessons/",
        {"day": day, "period": str(period.public_id), "assignment": assignment.pk, **extra},
        format="json",
    )


# --- the school day -------------------------------------------------------------------------


def test_the_default_school_day(admin, school):
    body = admin.get(f"{API}/school-day/").json()
    assert [d["name"] for d in body["days"]] == [
        "Monday",
        "Tuesday",
        "Wednesday",
        "Thursday",
        "Friday",
    ]
    assert [p["starts_at"] for p in body["periods"]][:3] == ["08:00", "08:45", "09:30"]
    assert [p["kind"] for p in body["periods"]].count("lesson") == 6


def test_changing_the_school_day_asks_before_removing_lessons(admin, classes, subjects):
    first = _periods()[0]
    assert _place(admin, classes["JHS 1A"], subjects["MTH"], 0, first).status_code == 201
    day = admin.get(f"{API}/school-day/").json()
    periods = [p for p in day["periods"] if p["id"] != str(first.public_id)]
    body = {"days": [0, 1, 2, 3, 4], "periods": periods}
    refused = admin.put(f"{API}/school-day/", body, format="json")
    assert refused.status_code == 409 and refused.json()["code"] == "lessons_affected"
    done = admin.put(f"{API}/school-day/", {**body, "confirm": True}, format="json")
    assert done.status_code == 200 and len(done.json()["periods"]) == 7
    assert Lesson.objects.count() == 0

    overlap = [
        {"starts_at": "08:00", "ends_at": "09:00"},
        {"starts_at": "08:30", "ends_at": "09:30"},
    ]
    bad = admin.put(f"{API}/school-day/", {"days": [0], "periods": overlap}, format="json")
    assert bad.status_code == 400 and bad.json()["code"] == "invalid_school_day"


# --- building a week ------------------------------------------------------------------------


def test_place_lessons_and_the_checks(admin, classes, subjects):
    jhs, p5 = classes["JHS 1A"], classes["Primary 5A"]
    periods = _periods()
    empty = admin.get(f"{API}/classes/{jhs.public_id}/?version=current").json()
    assert empty["timetable"] is None
    assert {u["code"]: u["count"] for u in empty["problems"]["unscheduled"]} == {
        "MTH": 5,
        "ENG": 4,
        "FRE": 2,
    }

    placed = _place(admin, jhs, subjects["MTH"], 0, periods[0])
    assert placed.status_code == 201, placed.json()
    body = placed.json()
    assert body["timetable"]["status"] == "draft" and body["timetable"]["version"] == 1
    assert body["lessons"][0]["teacher"]["last_name"] == "Mensah"

    busy = _place(admin, p5, subjects["P5_MTH"], 0, periods[0])
    assert busy.status_code == 409 and busy.json()["code"] == "teacher_busy"
    assert busy.json()["school_class"] == "JHS 1A"
    taken = _place(admin, jhs, subjects["ENG"], 0, periods[0])
    assert taken.json()["code"] == "slot_taken"
    lunch = Period.objects.get(kind="lunch")
    assert _place(admin, jhs, subjects["ENG"], 0, lunch).json()["code"] == "not_a_lesson_period"
    assert _place(admin, jhs, subjects["ENG"], 5, periods[1]).json()["code"] == ("not_a_school_day")
    assert _place(admin, jhs, subjects["P5_MTH"], 1, periods[1]).json()["code"] == "wrong_class"

    for day in range(1, 5):
        assert _place(admin, jhs, subjects["MTH"], day, periods[0]).status_code == 201
    too_many = _place(admin, jhs, subjects["MTH"], 0, periods[1])
    assert too_many.json()["code"] == "too_many_lessons"

    lab = _place(admin, jhs, subjects["ENG"], 0, periods[1], room="Lab 2")
    assert lab.status_code == 201
    eng_p5 = ClassSubject.objects.create(
        school_class=p5, subject=subjects["ENG"].subject, periods_per_week=4
    )
    room = _place(admin, p5, eng_p5, 0, periods[1], room="lab 2")
    assert room.json()["code"] == "room_busy"


def test_moving_onto_another_lesson_swaps_them(admin, classes, subjects):
    jhs = classes["JHS 1A"]
    periods = _periods()
    _place(admin, jhs, subjects["MTH"], 0, periods[0])
    body = _place(admin, jhs, subjects["ENG"], 0, periods[1]).json()
    maths = next(x for x in body["lessons"] if x["subject"]["code"] == "MTH")
    moved = admin.patch(
        f"{API}/lessons/{maths['id']}/",
        {"day": 0, "period": str(periods[1].public_id)},
        format="json",
    ).json()
    where = {x["subject"]["code"]: x["period"] for x in moved["lessons"]}
    assert where == {"MTH": str(periods[1].public_id), "ENG": str(periods[0].public_id)}
    gone = admin.delete(f"{API}/lessons/{maths['id']}/").json()
    assert [x["subject"]["code"] for x in gone["lessons"]] == ["ENG"]


def test_auto_fill_publish_and_versions(admin, classes, subjects, member, sign_in):
    jhs = classes["JHS 1A"]
    filled = admin.post(f"{API}/classes/{jhs.public_id}/auto-fill/").json()
    assert filled["auto_fill"] == {"placed": 11, "left": 0}
    kinds = {c["kind"] for c in filled["problems"]["conflicts"]}
    assert kinds == {"no_teacher"}  # French has no teacher: a warning, not a blocker
    assert filled["problems"]["unscheduled"] == []

    published = admin.post(f"{API}/classes/{jhs.public_id}/publish/").json()
    assert published["timetable"]["status"] == "published"

    # Teachers see the timetables of the classes they lead or teach in, not others'.
    stranger = sign_in(member("teacher", name="Esi Badu"))
    assert stranger.get(f"{API}/classes/{jhs.public_id}/").status_code == 404
    lead = member("teacher")
    jhs.class_teacher = lead
    jhs.save()
    teacher = sign_in(lead)
    seen = teacher.get(f"{API}/classes/{jhs.public_id}/").json()
    assert len(seen["lessons"]) == 11 and seen["can_edit"] is False
    assert teacher.post(f"{API}/classes/{jhs.public_id}/edit/").status_code == 403

    draft = admin.post(f"{API}/classes/{jhs.public_id}/edit/").json()
    assert draft["timetable"] == {**draft["timetable"], "status": "draft", "version": 2}
    assert len(draft["lessons"]) == 11  # a copy of the published week
    admin.post(f"{API}/classes/{jhs.public_id}/clear/")
    assert len(teacher.get(f"{API}/classes/{jhs.public_id}/").json()["lessons"]) == 11
    back = admin.post(f"{API}/classes/{jhs.public_id}/discard/").json()
    assert back["timetable"]["status"] == "published" and back["timetable"]["version"] == 1
    overview = admin.get(f"{API}/overview/").json()["results"]
    row = next(r for r in overview if r["name"] == "JHS 1A")
    assert row == {**row, "published_version": 1, "draft_version": None}


def test_publishing_is_blocked_by_a_double_booked_teacher(admin, classes, subjects, teachers):
    jhs, p5 = classes["JHS 1A"], classes["Primary 5A"]
    first = _periods()[0]
    _place(admin, jhs, subjects["ENG"], 0, first)
    _place(admin, p5, subjects["P5_MTH"], 0, first)
    # Later, English in JHS 1A is given to Mr Mensah, who teaches Primary 5A then.
    ClassSubject.objects.filter(pk=subjects["ENG"].pk).update(teacher=teachers["Mensah"])
    blocked = admin.post(f"{API}/classes/{jhs.public_id}/publish/")
    assert blocked.status_code == 409 and blocked.json()["code"] == "has_clashes"


def test_teacher_view_and_todays_lessons(admin, classes, subjects, teachers):
    jhs = classes["JHS 1A"]
    periods = _periods()
    _place(admin, jhs, subjects["MTH"], 0, periods[0])
    _place(admin, jhs, subjects["MTH"], 0, periods[2], room="Lab 2")
    mensah = teachers["Mensah"]
    assert admin.get(f"{API}/teachers/{mensah.public_id}/").json()["lessons"] == []  # draft
    current = admin.get(f"{API}/teachers/{mensah.public_id}/?version=current").json()
    assert current["periods_per_week"] == 2
    admin.post(f"{API}/classes/{jhs.public_id}/publish/")
    week = admin.get(f"{API}/teachers/{mensah.public_id}/").json()
    assert [x["school_class"]["name"] for x in week["lessons"]] == ["JHS 1A", "JHS 1A"]

    monday = timezone.make_aware(datetime(2026, 11, 23, 10, 0))  # in term 1
    today = services.today(mensah, now=monday)["lessons"]
    assert [(x["starts_at"].strftime("%H:%M"), x["state"], x["room"]) for x in today] == [
        ("08:00", "done", ""),
        ("09:50", "now", "Lab 2"),
    ]
    assert services.today(mensah, now=monday.replace(day=24))["lessons"] == []  # Tuesday


def test_parents_only_see_their_childrens_classes(admin, classes, member, sign_in):
    parent = sign_in(member("parent"))
    response = parent.get(f"{API}/classes/{classes['JHS 1A'].public_id}/")
    assert response.status_code == 404
    assert Timetable.objects.count() == 0

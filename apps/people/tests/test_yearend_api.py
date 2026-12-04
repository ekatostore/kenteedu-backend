"""Year end against the test school database: closing a term (06/12) and what it locks,
promotion (05/08) with marks, SMS and undo, and student ID cards (05/12)."""

from datetime import date

import pytest
from django.utils import timezone

from apps.academics.models import AcademicYear, ClassSubject, Subject, Term
from apps.attendance.models import AttendanceSettings
from apps.attendance.services import check_date
from apps.core.errors import ApiError
from apps.exams.services import assessments
from apps.people.models import Enrollment, Guardian, Student, StudentGuardian
from apps.people.services import idcards
from apps.timetable.models import Lesson, Period, Timetable

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])

API = "/api/v1"
NEXT_YEAR = {
    "name": "2027/2028",
    "starts_on": "2027-09-07",
    "ends_on": "2028-07-21",
    "terms": [
        {"starts_on": "2027-09-07", "ends_on": "2027-12-17"},
        {"starts_on": "2028-01-10", "ends_on": "2028-04-07"},
        {"starts_on": "2028-04-24", "ends_on": "2028-07-21"},
    ],
}


@pytest.fixture
def admin(member, sign_in):
    return sign_in(member("school_admin", name="Ama Owusu"))


@pytest.fixture
def pupils(classes, year):
    """Primary 5A: Ama, Kojo · Primary 5B: Esi · JHS 1A: Yaw, Abena (JHS 1 is the top level
    here, so JHS 1A graduates)."""
    made = {}
    plan = [
        ("Ama", "Primary 5A"),
        ("Kojo", "Primary 5A"),
        ("Esi", "Primary 5B"),
        ("Yaw", "JHS 1A"),
        ("Abena", "JHS 1A"),
    ]
    for i, (first, class_name) in enumerate(plan):
        student = Student.objects.create(
            admission_number=f"NB-2026-03{i}",
            first_name=first,
            last_name="Mensah",
            gender="female" if first in ("Ama", "Esi", "Abena") else "male",
            date_of_birth=date(2014, 1, 1 + i),
            admission_date=year.starts_on,
        )
        Enrollment.objects.create(
            student=student, year=year, school_class=classes[class_name], enrolled_on=year.starts_on
        )
        guardian = Guardian.objects.create(full_name=f"Parent of {first}", phone=f"+23324411100{i}")
        StudentGuardian.objects.create(student=student, guardian=guardian, is_primary=True)
        made[first] = student
    return made


def _term(year) -> Term:
    return year.terms.get(number=1)


# --- closing a term ---------------------------------------------------------------------------


def test_checks_then_close_the_last_term_and_start_the_new_year(admin, pupils, year):
    term = _term(year)
    url = f"{API}/academics/terms/{term.public_id}/close/"
    screen = admin.get(url).json()
    assert screen["is_last_term"] is True and screen["next_term"] is None
    checks = {c["key"]: c for c in screen["checks"]}
    assert checks["registers"]["state"] == "warning"  # nothing taken yet
    assert checks["report_cards"]["detail"] == "0 of 3 classes"
    assert checks["lock"]["detail"] == "Will lock when you close the term"

    refused = admin.post(url, {}, format="json")
    assert refused.status_code == 409 and refused.json()["code"] == "checks_failing"
    assert {c["key"] for c in refused.json()["checks"]} >= {"registers", "grades"}
    no_year = admin.post(url, {"force": True}, format="json")
    assert no_year.status_code == 400 and no_year.json()["code"] == "next_year_required"

    closed = admin.post(url, {"force": True, "next_year": NEXT_YEAR}, format="json")
    assert closed.status_code == 200, closed.json()
    body = closed.json()
    assert body["new_year"]["name"] == "2027/2028" and body["next_term"]["name"] == "Term 1"
    assert set(body["closed_with_warnings"]) >= {"registers", "report_cards"}
    year.refresh_from_db()
    assert year.status == AcademicYear.Status.CLOSED  # read-only now
    assert AcademicYear.objects.get(name="2027/2028").status == AcademicYear.Status.CURRENT

    # Locked: registers and results for the closed term.
    term.refresh_from_db()
    with pytest.raises(ApiError) as caught:
        check_date(date(2026, 11, 2), "morning", AttendanceSettings.load())
    assert caught.value.get_codes() == "term_closed"
    with pytest.raises(ApiError) as caught:
        assessments.create(term, {})
    assert caught.value.get_codes() == "term_closed"

    again = admin.post(url, {"force": True}, format="json")
    assert again.status_code == 409 and again.json()["code"] == "already_closed"
    reopen = admin.post(f"{API}/academics/terms/{term.public_id}/reopen/")
    assert reopen.status_code == 409 and reopen.json()["code"] == "year_closed"


def test_close_mid_year_carries_the_timetable_and_reopens(admin, classes, year):
    first = _term(year)
    year.terms.create(
        number=2, name="Term 2", starts_on=date(2027, 1, 11), ends_on=date(2027, 4, 9)
    )
    subject = Subject.objects.create(code="MTH", name="Mathematics")
    assignment = ClassSubject.objects.create(school_class=classes["JHS 1A"], subject=subject)
    period = Period.objects.create(position=0, starts_at="08:00", ends_at="08:40")
    timetable = Timetable.objects.create(
        school_class=classes["JHS 1A"], term=first, status=Timetable.Status.PUBLISHED
    )
    Lesson.objects.create(timetable=timetable, day=0, period=period, assignment=assignment)

    url = f"{API}/academics/terms/{first.public_id}/close/"
    bad_dates = admin.post(
        url, {"force": True, "starts_on": "2026-12-01", "ends_on": "2027-04-09"}, format="json"
    )
    assert bad_dates.status_code == 400  # Term 2 would overlap Term 1
    closed = admin.post(
        url, {"force": True, "starts_on": "2027-01-12", "ends_on": "2027-04-09"}, format="json"
    )
    assert closed.status_code == 200, closed.json()
    assert closed.json()["timetables_copied"] == 1
    assert closed.json()["next_term"]["starts_on"] == "2027-01-12"
    copied = Timetable.objects.get(term__number=2, school_class=classes["JHS 1A"])
    assert copied.status == Timetable.Status.PUBLISHED and copied.lessons.count() == 1
    listed = admin.get(f"{API}/academics/years/").json()
    mine = next(y for y in listed if y["id"] == str(year.public_id))
    terms = {t["name"]: t for t in mine["terms"]}
    assert terms["Term 1"]["closed_at"] is not None and terms["Term 2"]["closed_at"] is None

    reopened = admin.post(f"{API}/academics/terms/{first.public_id}/reopen/")
    assert reopened.status_code == 200 and reopened.json()["closed_at"] is None
    first.refresh_from_db()
    assert first.closed_at is None


def test_teachers_cant_close_terms(member, sign_in, year):
    teacher = sign_in(member("teacher"))
    response = teacher.get(f"{API}/academics/terms/{_term(year).public_id}/close/")
    assert response.status_code == 403


# --- promotion --------------------------------------------------------------------------------


def _next_year():
    return AcademicYear.objects.create(
        name="2027/2028", starts_on=date(2027, 9, 7), ends_on=date(2028, 7, 21)
    )


def test_promote_with_marks_sms_and_undo(admin, pupils, classes, year, sms_outbox):
    to_year = _next_year()
    url = f"{API}/students/promotion/"
    query = {"from_year": str(year.public_id), "to_year": str(to_year.public_id)}
    screen = admin.get(url, query).json()
    assert screen["ready"] is False and "Term 1" in screen["not_ready_because"]
    rows = {r["class"]["name"]: r for r in screen["classes"]}
    assert rows["Primary 5A"]["promote_to"] == str(classes["JHS 1A"].public_id)
    assert rows["JHS 1A"]["promote_to"] == "graduate"
    assert screen["summary"] == {
        "promoted": 3,
        "repeating": 0,
        "graduating": 2,
        "leaving": 0,
        "total": 5,
    }
    early = admin.post(url, query, format="json")
    assert early.status_code == 409 and early.json()["code"] == "year_not_finished"

    Term.objects.filter(year=year).update(closed_at=timezone.now())
    for name, outcome in (("Kojo", "repeat"), ("Abena", "leave")):
        marked = admin.put(
            f"{url}marks/",
            {
                "student": str(pupils[name].public_id),
                "year": str(year.public_id),
                "outcome": outcome,
            },
            format="json",
        )
        assert marked.status_code == 200
    assert len(admin.get(f"{url}marks/", {"year": str(year.public_id)}).json()) == 2
    summary = admin.get(url, query).json()["summary"]
    assert summary == {"promoted": 2, "repeating": 1, "graduating": 1, "leaving": 1, "total": 5}

    before = len(sms_outbox)
    started = admin.post(url, {**query, "notify_guardians": True}, format="json")
    assert started.status_code == 202, started.json()
    run_id = started.json()["id"]
    run = admin.get(f"{url}{run_id}/").json()
    assert run["status"] == "done" and run["can_undo"] is True
    new = dict(
        Enrollment.objects.filter(year=to_year).values_list(
            "student__first_name", "school_class__section"
        )
    )
    assert new == {"Ama": "A", "Esi": "A", "Kojo": "A"}  # Kojo repeats Primary 5A
    assert (
        Enrollment.objects.get(year=to_year, student=pupils["Ama"]).school_class
        == classes["JHS 1A"]
    )
    pupils["Yaw"].refresh_from_db()
    pupils["Abena"].refresh_from_db()
    assert pupils["Yaw"].status == Student.Status.GRADUATED
    assert pupils["Abena"].status == Student.Status.WITHDRAWN
    assert pupils["Abena"].leaving_reason == "end_of_year"
    texts = [m.message for m in sms_outbox[before:]]
    assert any("Ama has been promoted to JHS 1A for 2027/28" in t for t in texts)
    assert any("Yaw has completed JHS 1A and graduated" in t for t in texts)
    assert not any("Kojo" in t for t in texts)  # repeating: the school tells them itself
    assert len(texts) == 3  # Ama, Esi, Yaw

    twice = admin.post(url, query, format="json")
    assert twice.status_code == 409 and twice.json()["code"] == "already_promoted"

    undone = admin.post(f"{url}{run_id}/undo/")
    assert undone.status_code == 200 and undone.json()["status"] == "undone"
    assert not Enrollment.objects.filter(year=to_year).exists()
    pupils["Yaw"].refresh_from_db()
    assert pupils["Yaw"].status == Student.Status.ACTIVE and pupils["Yaw"].left_on is None


# --- ID cards ---------------------------------------------------------------------------------


def test_id_cards_pdf_and_qr_check(admin, pupils, classes, year, member, sign_in, school):
    url = f"{API}/students/id-cards/"
    response = admin.get(url, {"class": str(classes["JHS 1A"].public_id)})
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf"
    assert response.content.startswith(b"%PDF") and response["X-Card-Count"] == "2"
    printer = admin.get(
        url,
        {
            "class": str(classes["Primary 5A"].public_id),
            "layout": "card",
            "side": "both",
            "qr": "0",
        },
    )
    assert printer.status_code == 200
    bad = admin.get(url, {"class": str(classes["JHS 1A"].public_id), "layout": "poster"})
    assert bad.status_code == 400

    teacher = sign_in(member("teacher"))  # teaches no class
    assert teacher.get(url, {"class": str(classes["JHS 1A"].public_id)}).status_code == 404

    [card, _] = idcards.cards(
        [pupils["Yaw"], pupils["Abena"]], classes["JHS 1A"], year, school_slug=school.slug
    )
    checked = admin.post(f"{url}check/", {"token": card["token"]}, format="json").json()
    assert checked["genuine"] is True and checked["active"] is True
    assert checked["student"]["full_name"] == "Yaw Mensah"
    forged = card["token"].replace("NB-2026-033", "NB-2026-034")
    assert admin.post(f"{url}check/", {"token": forged}, format="json").json() == {"genuine": False}

"""Dashboards (04/01–05), the school calendar and Reports & analytics (04/06) against the
test school database. The dashboards are read at a fixed moment: Monday 23 November 2026,
09:35, in Term 1."""

import zoneinfo
from datetime import date, datetime, time

import pytest
from django.core import mail

from apps.academics.models import CalendarEvent, ClassSubject, GradingScale, Subject
from apps.attendance.models import Mark, Register
from apps.dashboards import services
from apps.people.models import Enrollment, Guardian, Staff, Student, StudentGuardian
from apps.reports.models import ScheduledReport
from apps.reports.services import send_due
from apps.tenancy.middleware import resolve
from apps.timetable.models import Lesson, Period, Timetable

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])

API = "/api/v1"
NOW = datetime(2026, 11, 23, 9, 35, tzinfo=zoneinfo.ZoneInfo("Africa/Accra"))
MOTHER = "+233207113020"


@pytest.fixture
def route(school):
    return resolve(school.slug)


@pytest.fixture
def world(classes, year, member):
    """JHS 1A: Efua and Yaw (taught by Mr. Mensah, its class teacher) · Primary 5A: Kofi
    (Efua's brother) and Ama. Monday's JHS 1A register: Efua present, Yaw absent."""
    term = year.terms.get(number=1)
    scale = GradingScale.objects.create(
        name="GES Basic", class_score_weight=30, exam_weight=70, is_default=True
    )
    for grade, low, high in (("1", 80, 100), ("2", 50, 79), ("3", 0, 49)):
        scale.bands.create(grade=grade, low=low, high=high)
    teacher_account = member("teacher", name="Kojo Mensah")
    teacher = Staff.objects.create(
        staff_id="ST-001",
        title="Mr.",
        first_name="Kojo",
        last_name="Mensah",
        phone="+233244000001",
        account=teacher_account,
    )
    jhs = classes["JHS 1A"]
    jhs.class_teacher = teacher_account
    jhs.room = "Room 12"
    jhs.save()
    pupils = {}
    for i, (first, class_name) in enumerate(
        [("Efua", "JHS 1A"), ("Yaw", "JHS 1A"), ("Kofi", "Primary 5A"), ("Ama", "Primary 5A")]
    ):
        student = Student.objects.create(
            admission_number=f"NB-2026-04{i}",
            first_name=first,
            last_name="Boateng" if first in ("Efua", "Kofi") else "Darko",
            gender="female" if first in ("Efua", "Ama") else "male",
            date_of_birth=date(2014, 1, 1 + i),
            admission_date=date(2026, 9, 1 + i),
        )
        Enrollment.objects.create(
            student=student, year=year, school_class=classes[class_name], enrolled_on=year.starts_on
        )
        pupils[first] = student
    mother = Guardian.objects.create(full_name="Grace Boateng", phone=MOTHER)
    for name in ("Efua", "Kofi"):
        StudentGuardian.objects.create(student=pupils[name], guardian=mother, is_primary=True)
    maths = Subject.objects.create(code="MTH", name="Mathematics")
    assignment = ClassSubject.objects.create(school_class=jhs, subject=maths, teacher=teacher)
    timetable = Timetable.objects.create(
        school_class=jhs, term=term, status=Timetable.Status.PUBLISHED
    )
    for position, (start, end) in enumerate([(time(8), time(8, 40)), (time(9, 45), time(10, 25))]):
        period = Period.objects.create(position=position, starts_at=start, ends_at=end)
        Lesson.objects.create(timetable=timetable, day=0, period=period, assignment=assignment)
    register = Register.objects.create(
        school_class=jhs,
        date=NOW.date(),
        session="morning",
        term=term,
        status=Register.Status.SUBMITTED,
    )
    Mark.objects.create(register=register, student=pupils["Efua"], status="present")
    Mark.objects.create(register=register, student=pupils["Yaw"], status="absent")
    CalendarEvent.objects.create(
        title="PTA general meeting",
        starts_on=date(2026, 12, 4),
        starts_at=time(16),
        location="Library",
        audience="parents",
    )
    CalendarEvent.objects.create(
        title="Staff meeting", starts_on=date(2026, 11, 25), audience="staff"
    )
    return {"term": term, "teacher": teacher_account, "pupils": pupils, "mother": mother}


def _admin(member):
    account = member("school_admin", name="Ama Owusu")
    Staff.objects.create(
        staff_id="ST-002",
        title="Mrs.",
        first_name="Ama",
        last_name="Owusu",
        phone="+233244000002",
        account=account,
    )
    return account


# --- dashboards -------------------------------------------------------------------------------


def test_admin_dashboard(world, member, route):
    data = services.for_account(_admin(member), route, now=NOW)
    assert data["kind"] == "admin" and data["greeting"] == "Akwaaba, Madam Owusu."
    assert data["summary"] == "1 of 4 students are in school today."
    w = data["widgets"]
    assert w["students"] == {"count": 4, "new_this_term": 0}  # admitted before 8 Sep
    assert w["present_today"]["rate"] == 50.0 and w["present_today"]["absent"] == 1
    stages = {s["stage"]: s["rate"] for s in w["attendance_by_stage"]}
    assert 50.0 in stages.values()
    assert set(w["fees"]) >= {"collected", "expected", "paid_in_full", "part_paid", "not_paid"}
    assert len(w["recent_admissions"]) == 4
    assert w["recent_admissions"][0]["full_name"] == "Ama Darko"  # newest first
    titles = [i["title"] for i in w["coming_up"]]
    assert "Staff meeting" in titles and "PTA general meeting" not in titles  # parents only
    assert data["core_modules_only"] is False and "academic_tasks" not in w
    assert "take_attendance" in data["actions"]


def test_teacher_dashboard(world, route):
    data = services.for_account(world["teacher"], route, now=NOW)
    assert data["kind"] == "teacher" and data["greeting"] == "Good morning, Mr. Mensah."
    assert data["summary"] == "You have 2 lessons today."  # the register is in
    states = [lesson["state"] for lesson in data["widgets"]["todays_lessons"]]
    assert states == ["attendance_taken", "upcoming"]
    [jhs] = data["widgets"]["my_classes"]
    assert jhs["name"] == "JHS 1A" and jhs["role"] == "Class teacher" and jhs["students"] == 2
    assert data["widgets"]["present_in_my_class"] == {
        "present": 1,
        "students": 2,
        "class_name": "JHS 1A",
        "status": "submitted",
    }
    assert data["widgets"]["remarks_due"]["count"] == 2


def test_parent_dashboard(world, member, route):
    parent = member("parent", phone=MOTHER, email=None, name="Grace Boateng")
    Guardian.objects.filter(pk=world["mother"].pk).update(account=parent)
    data = services.for_account(parent, route, now=NOW)
    assert data["kind"] == "parent" and data["greeting"] == "Good morning, Grace"
    assert [c["full_name"] for c in data["children"]] == ["Efua Boateng", "Kofi Boateng"]
    assert data["children"][0]["selected"] is True
    assert data["widgets"]["attendance"]["rate"] == 100.0
    assert data["widgets"]["results"] is None  # nothing published yet
    titles = [i["title"] for i in data["widgets"]["calendar"]]
    assert "PTA general meeting" in titles and "Staff meeting" not in titles
    kofi = services.for_account(parent, route, now=NOW, child_id=world["pupils"]["Kofi"].public_id)
    assert [c["selected"] for c in kofi["children"]] == [False, True]


def test_student_dashboard(world, member, route):
    account = member("student", name="Yaw Darko")
    Student.objects.filter(pk=world["pupils"]["Yaw"].pk).update(account=account)
    data = services.for_account(account, route, now=NOW)
    assert data["kind"] == "student" and data["greeting"] == "Hi Yaw!"
    assert data["summary"] == "Mathematics with Mr. Mensah starts in 10 minutes in Room 12."
    assert [x["state"] for x in data["widgets"]["today"]] == ["done", "next"]
    assert data["widgets"]["attendance"]["rate"] == 0.0
    assert data["class_name"] == "JHS 1A"


def test_dashboard_endpoint(world, member, sign_in):
    response = sign_in(_admin(member)).get(f"{API}/dashboard/")
    assert response.status_code == 200 and response.json()["kind"] == "admin"


# --- calendar ---------------------------------------------------------------------------------


def test_calendar_events(world, member, sign_in):
    admin = sign_in(_admin(member))
    made = admin.post(
        f"{API}/academics/events/",
        {
            "title": "Speech & Prize-Giving Day",
            "starts_on": "2026-11-27",
            "starts_at": "10:00",
            "location": "Main Hall",
        },
        format="json",
    )
    assert made.status_code == 201, made.json()
    bad = admin.post(
        f"{API}/academics/events/",
        {"title": "Sports week", "starts_on": "2026-11-27", "ends_on": "2026-11-20"},
        format="json",
    )
    assert bad.status_code == 400
    teacher = sign_in(world["teacher"])
    listed = teacher.get(f"{API}/academics/events/", {"from": "2026-11-23"}).json()["results"]
    assert [i["title"] for i in listed][:3] == [
        "Staff meeting",
        "Speech & Prize-Giving Day",
        "Term 1 ends",
    ]
    assert (
        teacher.post(
            f"{API}/academics/events/", {"title": "x", "starts_on": "2026-12-01"}, format="json"
        ).status_code
        == 403
    )
    removed = admin.delete(f"{API}/academics/events/{made.json()['id']}/")
    assert removed.status_code == 204


# --- reports ----------------------------------------------------------------------------------


def _csv(response) -> list[list[str]]:
    import csv
    import io

    return list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))


def test_reports_catalogue_and_downloads(world, member, sign_in):
    admin = sign_in(_admin(member))
    sections = {s["key"]: s for s in admin.get(f"{API}/reports/").json()["sections"]}
    assert set(sections) == {"students", "academics", "attendance", "finance"}
    assert sections["finance"]["module"] == "fees"

    enrolment = _csv(admin.get(f"{API}/reports/enrolment/"))
    assert enrolment[0] == ["Stage", "Level", "Class", "Boys", "Girls", "Total", "Capacity"]
    assert enrolment[-1][2:6] == ["All classes", "2", "2", "4"]
    pdf = admin.get(f"{API}/reports/class_lists/", {"output": "pdf"})
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    absent = _csv(admin.get(f"{API}/reports/chronic_absence/"))
    assert [row[1] for row in absent[1:]] == ["Yaw Darko"]
    summary = _csv(admin.get(f"{API}/reports/attendance_summary/"))
    assert len(summary) == 3  # header, Efua, Yaw (Primary 5A had no register)
    no_class = admin.get(f"{API}/reports/broadsheet/")
    assert no_class.status_code == 400
    assert admin.get(f"{API}/reports/nothing/").status_code == 404
    for key in (
        "class_performance",
        "subject_analysis",
        "fee_collection",
        "defaulters",
        "cash_book",
        "admissions_leavers",
    ):
        assert admin.get(f"{API}/reports/{key}/").status_code == 200, key

    teacher = sign_in(world["teacher"])
    keys = {s["key"] for s in teacher.get(f"{API}/reports/").json()["sections"]}
    assert "finance" not in keys  # school-wide money figures
    lists = _csv(teacher.get(f"{API}/reports/class_lists/", {"output": "csv"}))
    assert {row[0] for row in lists[1:]} == {"JHS 1A"}  # only their class
    assert teacher.get(f"{API}/reports/cash_book/").status_code == 403


def test_parents_get_no_reports(world, member, sign_in):
    parent = member("parent", phone=MOTHER, email=None)
    client = sign_in(parent)
    assert client.get(f"{API}/reports/").json() == {"sections": []}
    assert client.get(f"{API}/reports/enrolment/").status_code == 403


def test_scheduled_reports(world, member, sign_in, route):
    admin_account = _admin(member)
    admin = sign_in(admin_account)
    made = admin.post(
        f"{API}/reports/scheduled/",
        {
            "report": "enrolment",
            "frequency": "weekly",
            "weekday": 0,
            "recipients": ["Head@Northbridge.edu.gh"],
        },
        format="json",
    )
    assert made.status_code == 201, made.json()
    assert made.json()["recipients"] == ["head@northbridge.edu.gh"]
    before = len(mail.outbox)
    sent = admin.post(f"{API}/reports/scheduled/{made.json()['id']}/send-now/")
    assert sent.status_code == 200, sent.json()
    email = mail.outbox[before]
    assert "Enrolment summary" in email.subject
    [(name, content, mimetype)] = email.attachments
    assert name.startswith("enrolment-") and mimetype == "text/csv"
    text = content.decode("utf-8") if isinstance(content, bytes) else content
    assert text.startswith("\ufeff") and not text.startswith("\ufeff\ufeff")  # one BOM
    assert "All classes" in text

    schedule = ScheduledReport.objects.get(public_id=made.json()["id"])
    ScheduledReport.objects.filter(pk=schedule.pk).update(last_sent_on=None)
    assert send_due(route, today=date(2026, 11, 30)) == 1  # a Monday
    assert send_due(route, today=date(2026, 11, 30)) == 0  # once a day
    assert send_due(route, today=date(2026, 12, 1)) == 0  # not its day

    teacher = sign_in(world["teacher"])
    refused = teacher.post(
        f"{API}/reports/scheduled/",
        {
            "report": "cash_book",
            "frequency": "monthly",
            "day_of_month": 1,
            "recipients": ["kojo@northbridge.edu.gh"],
        },
        format="json",
    )
    assert refused.status_code == 403
    assert teacher.get(f"{API}/reports/scheduled/").json() == []  # not theirs

"""Attendance API against the test school database: registers, SMS to guardians, who may take
which register, today's registers, reports, exports and the figures on other screens.

The term is built around today, so the tests pass whatever day they run."""

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.academics.models import AcademicYear
from apps.attendance.models import Register
from apps.people.models import Enrollment, Guardian, Staff, Student, StudentGuardian

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])

API = "/api/v1/attendance"


def _school_day(back=0):
    """The latest weekday on or before today, `back` weekdays earlier."""
    day = timezone.localdate()
    while day.weekday() > 4:
        day -= timedelta(days=1)
    while back:
        day -= timedelta(days=1)
        if day.weekday() < 5:
            back -= 1
    return day


@pytest.fixture
def year(school):
    today = timezone.localdate()
    current = AcademicYear.objects.create(
        name=f"{today.year}/{today.year + 1}",
        starts_on=today - timedelta(days=60),
        ends_on=today + timedelta(days=200),
        status="current",
    )
    current.terms.create(
        number=1,
        name="Term 1",
        starts_on=today - timedelta(days=60),
        ends_on=today + timedelta(days=60),
    )
    return current


@pytest.fixture
def pupils(classes, year):
    """Three students in JHS 1A; Yaw's mother has a phone for the absence SMS."""
    school_class = classes["JHS 1A"]
    made = {}
    for i, (first, last, gender) in enumerate(
        [("Efua", "Boateng", "female"), ("Yaw", "Darko", "male"), ("Esi", "Badu", "female")]
    ):
        student = Student.objects.create(
            admission_number=f"NB-2026-{i:04d}",
            first_name=first,
            last_name=last,
            gender=gender,
            admission_date=year.starts_on,
        )
        Enrollment.objects.create(
            student=student, year=year, school_class=school_class, enrolled_on=year.starts_on
        )
        made[first] = student
    mother = Guardian.objects.create(full_name="Ama Darko", phone="+233207113020")
    StudentGuardian.objects.create(
        student=made["Yaw"], guardian=mother, relationship="Mother", is_primary=True
    )
    return made


@pytest.fixture
def admin(member, sign_in):
    return sign_in(member("school_admin", name="Ama Owusu"))


def _marks(pupils, **statuses):
    return [
        {
            "student": str(pupils[name].public_id),
            "status": statuses.get(name, "present"),
            "note": "Sick — mother called" if statuses.get(name) == "absent" else "",
        }
        for name in pupils
    ]


def _save(client, classes, pupils, day, *, submit=True, **statuses):
    return client.put(
        f"{API}/register/",
        {
            "school_class": str(classes["JHS 1A"].public_id),
            "date": day.isoformat(),
            "marks": _marks(pupils, **statuses),
            "submit": submit,
        },
        format="json",
    )


def test_take_a_register_and_text_the_guardian(admin, classes, pupils, sms_outbox):
    day = _school_day()
    query = f"school_class={classes['JHS 1A'].public_id}&date={day.isoformat()}"
    blank = admin.get(f"{API}/register/?{query}").json()
    assert blank["register"] is None and blank["problem"] is None
    assert [r["status"] for r in blank["rows"]] == [None, None, None]
    assert blank["send_sms_default"] is True

    before = len(sms_outbox)
    saved = _save(admin, classes, pupils, day, Yaw="absent", Esi="late")
    assert saved.status_code == 200, saved.json()
    body = saved.json()
    assert body["register"]["status"] == "submitted" and body["sms_queued"] == 1
    assert body["summary"] == {
        "students": 3,
        "present": 1,
        "absent": 1,
        "late": 1,
        "excused": 0,
        "unmarked": 0,
    }
    texts = sms_outbox[before:]
    assert [t.recipients for t in texts] == [["+233207113020"]]
    assert "Yaw (JHS 1A) was marked absent on" in texts[0].message  # the template's words

    # Correcting the register (Esi is excused) doesn't text Yaw's mother again.
    again = _save(admin, classes, pupils, day, Yaw="absent", Esi="excused")
    assert again.json()["summary"]["excused"] == 1
    assert len(sms_outbox) == before + 1
    draft = _save(admin, classes, pupils, day, submit=False)
    assert draft.json()["code"] == "already_submitted"


def test_mark_all_present_then_submit(admin, classes, pupils):
    day = _school_day()
    body = {"school_class": str(classes["JHS 1A"].public_id), "date": day.isoformat()}
    marked = admin.post(f"{API}/register/mark-all-present/", body, format="json").json()
    assert marked["register"]["status"] == "draft"
    assert marked["summary"]["present"] == 3


def test_every_student_needs_a_mark_to_submit(admin, classes, pupils):
    day = _school_day()
    response = admin.put(
        f"{API}/register/",
        {
            "school_class": str(classes["JHS 1A"].public_id),
            "date": day.isoformat(),
            "marks": _marks(pupils)[:2],
            "submit": True,
        },
        format="json",
    )
    assert response.json()["code"] == "unmarked" and response.json()["unmarked"] == 1
    draft = admin.put(
        f"{API}/register/",
        {
            "school_class": str(classes["JHS 1A"].public_id),
            "date": day.isoformat(),
            "marks": _marks(pupils)[:2],
        },
        format="json",
    )
    assert draft.json()["register"]["status"] == "draft"


def test_dates_and_sessions_that_are_refused(admin, classes, pupils):
    future = timezone.localdate() + timedelta(days=1)
    assert _save(admin, classes, pupils, future).json()["code"] == "not_a_school_day"
    saturday = timezone.localdate() - timedelta(days=(timezone.localdate().weekday() - 5) % 7)
    assert _save(admin, classes, pupils, saturday).json()["code"] == "not_a_school_day"
    afternoon = admin.put(
        f"{API}/register/",
        {
            "school_class": str(classes["JHS 1A"].public_id),
            "date": _school_day().isoformat(),
            "session": "afternoon",
            "marks": _marks(pupils),
            "submit": True,
        },
        format="json",
    )
    assert afternoon.json()["code"] == "invalid_session"

    admin.put(f"{API}/settings/", {"sessions": "morning_afternoon"}, format="json")
    afternoon = admin.put(
        f"{API}/register/",
        {
            "school_class": str(classes["JHS 1A"].public_id),
            "date": _school_day().isoformat(),
            "session": "afternoon",
            "marks": _marks(pupils),
            "submit": True,
        },
        format="json",
    )
    assert afternoon.status_code == 200
    wrong = admin.put(f"{API}/settings/", {"target_rate": 90, "follow_up_below": 95}, format="json")
    assert wrong.status_code == 400


def test_teachers_take_registers_for_their_own_classes(classes, pupils, member, sign_in):
    teacher = member("teacher", name="Kojo Mensah")
    Staff.objects.create(
        staff_id="ST-001",
        first_name="Kojo",
        last_name="Mensah",
        phone="+233244000001",
        account=teacher,
    )
    client = sign_in(teacher)
    assert client.get(f"{API}/classes/").json()["results"] == []
    day = _school_day()
    assert _save(client, classes, pupils, day).status_code == 404

    classes["JHS 1A"].class_teacher = teacher
    classes["JHS 1A"].save()
    names = [c["name"] for c in client.get(f"{API}/classes/").json()["results"]]
    assert names == ["JHS 1A"]
    assert _save(client, classes, pupils, day, Yaw="absent").status_code == 200
    today = client.get(f"{API}/today/").json()
    if today["school_day"]:  # weekends have no registers
        row = today["registers"][0]
        assert row["school_class"]["name"] == "JHS 1A" and row["students"] == 3
        if day == timezone.localdate():
            assert row["status"] == "submitted" and row["present"] == 2


def test_an_old_register_is_locked_for_teachers(admin, classes, pupils, member, sign_in):
    day = _school_day(back=10)
    assert _save(admin, classes, pupils, day).status_code == 200
    Register.objects.update(submitted_at=timezone.now() - timedelta(days=12))
    teacher = member("teacher")
    classes["JHS 1A"].class_teacher = teacher
    classes["JHS 1A"].save()
    locked = _save(sign_in(teacher), classes, pupils, day, Yaw="absent")
    assert locked.status_code == 409 and locked.json()["code"] == "register_locked"
    assert _save(admin, classes, pupils, day, Yaw="absent").status_code == 200  # admins can


def test_reports_and_figures(admin, classes, pupils):
    for back in range(3):
        _save(
            admin,
            classes,
            pupils,
            _school_day(back),
            Yaw="absent",
            Esi="late" if back == 0 else "present",
        )
    report = admin.get(f"{API}/reports/").json()
    assert report["counts"] == {"present": 5, "absent": 3, "late": 1, "excused": 0}
    assert report["rate"] == 66.7 and report["days_lost"] == 3
    assert report["below_count"] == 1
    below = report["below"][0]
    assert below["student"]["full_name"] == "Yaw Darko" and below["rate"] == 0.0
    assert below["guardian"] == {"name": "Ama Darko", "phone": "020 711 3020"}
    assert below["school_class"] == "JHS 1A"

    yaw = admin.get(f"{API}/students/{pupils['Yaw'].public_id}/").json()
    assert yaw["days_absent"] == 3 and yaw["rate"] == 0.0 and len(yaw["recent"]) == 3
    class_figures = admin.get(f"{API}/classes/{classes['JHS 1A'].public_id}/").json()
    assert class_figures["rate"] == 66.7
    rates = {r["student"]: r["rate"] for r in class_figures["students"]}
    assert rates[str(pupils["Efua"].public_id)] == 100.0
    stats = admin.get("/api/v1/students/stats/").json()
    assert stats["average_attendance"] == 66.7

    export = admin.get(f"{API}/reports/export/")
    text = export.content.decode("utf-8-sig")
    assert "Yaw Darko" in text and "0.0%" in text


def test_history_lists_registers(admin, classes, pupils):
    _save(admin, classes, pupils, _school_day(), Yaw="absent")
    rows = admin.get(f"{API}/history/?school_class={classes['JHS 1A'].public_id}").json()
    assert rows["results"][0]["counts"]["absent"] == 1
    assert rows["results"][0]["rate"] == 66.7


def test_only_the_class_teacher_takes_registers(admin, classes, pupils, member, sign_in):
    """Ghana's practice: the class teacher takes the register; a subject teacher of the same
    class can't; whole-school staff can stand in, and it says so."""
    from apps.academics.models import ClassSubject, Subject

    lead = member("teacher", name="Kofi Mensah")
    other = member("teacher", name="Abena Osei")
    staff = Staff.objects.create(
        staff_id="ST-002",
        first_name="Abena",
        last_name="Osei",
        phone="+233244000002",
        account=other,
    )
    maths = Subject.objects.create(code="MATH", name="Mathematics")
    ClassSubject.objects.create(school_class=classes["JHS 1A"], subject=maths, teacher=staff)
    classes["JHS 1A"].class_teacher = lead
    classes["JHS 1A"].save()
    day = _school_day()

    subject_teacher = sign_in(other)
    assert subject_teacher.get(f"{API}/classes/").json()["results"] == []
    refused = _save(subject_teacher, classes, pupils, day)
    assert refused.status_code == 403 and refused.json()["code"] == "not_class_teacher"
    assert "Kofi Mensah" in refused.json()["detail"]
    efua = pupils["Efua"].public_id
    assert subject_teacher.get(f"{API}/students/{efua}/").status_code == 404
    # ...but the profile and guardians are theirs to see.
    assert subject_teacher.get(f"/api/v1/students/{efua}/").json()["access"] == {
        "attendance": False,
        "results": False,
    }

    class_teacher = sign_in(lead)
    [row] = class_teacher.get(f"{API}/classes/").json()["results"]
    assert row["is_class_teacher"] is True and row["class_teacher"] == "Kofi Mensah"
    taken = _save(class_teacher, classes, pupils, day)
    assert taken.status_code == 200
    assert taken.json()["register"]["stand_in"] is False
    assert class_teacher.get(f"{API}/students/{efua}/").status_code == 200

    # An admin correcting the class teacher's register: still the class teacher's.
    corrected = _save(admin, classes, pupils, day, Yaw="late")
    assert corrected.status_code == 200
    assert corrected.json()["register"]["taken_by"] == "Kofi Mensah"
    assert corrected.json()["register"]["stand_in"] is False
    # An admin taking a register the class teacher didn't: standing in.
    covered = _save(admin, classes, pupils, _school_day(back=1))
    assert covered.status_code == 200
    assert covered.json()["register"]["taken_by"] == "Ama Owusu"
    assert covered.json()["register"]["stand_in"] is True
    assert covered.json()["school_class"]["class_teacher"] == "Kofi Mensah"


# --- offline sync (P1) ------------------------------------------------------------------------


def _sync(client, classes, pupils, day, *, base, submit=True, offline=True, force=False, **marks):
    return client.put(
        f"{API}/register/",
        {
            "school_class": str(classes["JHS 1A"].public_id),
            "date": day.isoformat(),
            "marks": _marks(pupils, **marks),
            "submit": submit,
            "base_updated_at": base,
            "offline": offline,
            "force": force,
        },
        format="json",
    )


def test_an_offline_register_arrives_once(admin, classes, pupils, sms_outbox):
    day = _school_day()
    before = len(sms_outbox)
    first = _sync(admin, classes, pupils, day, base=None, Yaw="absent")
    assert first.status_code == 200 and first.json()["sms_queued"] == (
        1 if day == timezone.localdate() else 0
    )
    # The phone lost the answer and sends the same register again: nothing happens twice.
    again = _sync(admin, classes, pupils, day, base=None, Yaw="absent")
    assert again.status_code == 200 and again.json()["unchanged"] is True
    assert len(sms_outbox) - before == first.json()["sms_queued"]
    assert Register.objects.count() == 1


def test_someone_else_changed_the_register(admin, classes, pupils, member, sign_in):
    day = _school_day()
    saw = _save(admin, classes, pupils, day, submit=False).json()["register"]["updated_at"]
    # Another device changes it after this phone went offline.
    later = _save(admin, classes, pupils, day, submit=False, Esi="late")
    assert later.status_code == 200
    conflict = _sync(admin, classes, pupils, day, base=saw, submit=False, Efua="absent")
    assert conflict.status_code == 409 and conflict.json()["code"] == "register_changed"
    # The teacher chooses "Keep mine".
    kept = _sync(admin, classes, pupils, day, base=saw, submit=False, force=True, Efua="absent")
    assert kept.status_code == 200
    statuses = {r["student"]["full_name"]: r["status"] for r in kept.json()["rows"]}
    assert statuses["Efua Boateng"] == "absent" and statuses["Esi Badu"] == "present"


def test_an_offline_register_for_another_day_texts_nobody(admin, classes, pupils, sms_outbox):
    day = _school_day(back=1)
    before = len(sms_outbox)
    saved = _sync(admin, classes, pupils, day, base=None, Yaw="absent")
    assert saved.status_code == 200 and saved.json()["sms_queued"] == 0
    assert len(sms_outbox) == before

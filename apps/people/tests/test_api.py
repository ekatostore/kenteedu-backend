"""People API, against the test school database: enrollment, guardians and the parent
portal, data scopes, staff, subjects & assignments, the import and the exports."""

import re
from datetime import date

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from apps.access.models import SchoolAccount
from apps.people.models import Guardian, Staff, Student, StudentGuardian

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])

API = "/api/v1"


@pytest.fixture
def admin(member, sign_in):
    return sign_in(member("school_admin", name="Ama Owusu"))


def _student(classes, **extra):
    body = {
        "first_name": "Kwame",
        "last_name": "Asante",
        "date_of_birth": "2015-03-12",
        "gender": "male",
        "school_class": str(classes["Primary 5A"].public_id),
        "guardians": [
            {
                "new": {"full_name": "Akosua Asante", "phone": "055 120 7781"},
                "relationship": "Mother",
            }
        ],
    }
    body.update(extra)
    return body


def _enroll(client, classes, **extra):
    response = client.post(f"{API}/students/", _student(classes, **extra), format="json")
    assert response.status_code == 201, response.json()
    return response.json()


# --- enrollment ---------------------------------------------------------------------------------


def test_enroll_a_student_with_a_guardian(admin, classes):
    body = _enroll(admin, classes)
    assert re.fullmatch(r"[A-Z]{2}-\d{4}-0001", body["admission_number"])
    assert body["status"] == "active"
    assert body["school_class"]["name"] == "Primary 5A"
    assert body["guardians"][0]["is_primary"] is True
    assert body["guardians"][0]["guardian"]["phone"] == "055 120 7781"
    assert body["health"] is None  # the Health module is off at this school

    listed = admin.get(f"{API}/students/").json()
    assert listed["count"] == 1
    row = listed["results"][0]
    assert row["school_class"]["name"] == "Primary 5A"
    assert row["guardian"] == {
        "name": "Akosua Asante",
        "phone": "055 120 7781",
        "relationship": "Mother",
    }
    stats = admin.get(f"{API}/students/stats/").json()
    assert stats["enrolled"] == 1 and stats["boys"] == 1 and stats["girls"] == 0


def test_enrollment_needs_a_guardian_unless_it_is_a_draft(admin, classes):
    missing = admin.post(f"{API}/students/", _student(classes, guardians=[]), format="json")
    assert missing.status_code == 400 and "guardians" in missing.json()
    draft = _enroll(admin, classes, guardians=[], draft=True)
    assert draft["status"] == "pending"
    assert admin.get(f"{API}/students/stats/").json()["pending"] == 1


def test_a_full_class_is_refused(admin, classes):
    classes["Primary 5A"].capacity = 1
    classes["Primary 5A"].save()
    _enroll(admin, classes)
    full = admin.post(f"{API}/students/", _student(classes, first_name="Ama"), format="json")
    assert full.status_code == 409 and full.json()["code"] == "class_full"
    _enroll(admin, classes, first_name="Ama", allow_over_capacity=True)


def test_without_a_current_year(admin, school):
    from apps.academics.models import GradeLevel, SchoolClass

    level = GradeLevel.objects.create(name="Primary 1")
    school_class = SchoolClass.objects.create(level=level, section="A")
    response = admin.post(f"{API}/students/", _student({"Primary 5A": school_class}), format="json")
    assert response.json()["code"] == "no_current_year"


def test_siblings_share_a_guardian(admin, classes):
    _enroll(admin, classes)
    _enroll(admin, classes, first_name="Efua", gender="female", date_of_birth="2017-01-04")
    assert Guardian.objects.count() == 1
    guardians = admin.get(f"{API}/guardians/").json()["results"]
    assert sorted(c["name"] for c in guardians[0]["children"]) == ["Efua Asante", "Kwame Asante"]


def test_admission_numbers_are_unique(admin, classes):
    _enroll(admin, classes, admission_number="NB-2026-0100")
    again = admin.post(
        f"{API}/students/", _student(classes, admission_number="nb-2026-0100"), format="json"
    )
    assert again.status_code == 409 and again.json()["code"] == "number_taken"


def test_change_and_move_class(admin, classes):
    student = _enroll(admin, classes)
    changed = admin.patch(
        f"{API}/students/{student['id']}/",
        {"house": "Aggrey", "school_class": str(classes["Primary 5B"].public_id)},
        format="json",
    ).json()
    assert changed["house"] == "Aggrey" and changed["school_class"]["name"] == "Primary 5B"


# --- leaving and the parent portal --------------------------------------------------------------


def test_guardian_portal_invitation_by_sms(admin, classes, sms_outbox):
    student = _enroll(admin, classes)
    guardian = Guardian.objects.get()
    response = admin.post(
        f"{API}/guardians/invite/", {"guardians": [str(guardian.public_id)]}, format="json"
    )
    assert response.json()["invited"] == 1
    guardian.refresh_from_db()
    assert guardian.account.status == "invited" and guardian.account.role.key == "parent"
    assert sms_outbox[-1].recipients == ["+233551207781"]
    assert "Parent" in sms_outbox[-1].message
    listed = admin.get(f"{API}/students/{student['id']}/").json()
    assert listed["guardians"][0]["guardian"]["portal"]["status"] == "invited"


def _active_parent(guardian):
    """A guardian who accepted their portal invitation."""
    from apps.access.models import Role
    from apps.access.services import invitations
    from apps.tenancy.models import School

    account = invitations.invite(
        School.objects.get(),
        invitations.Invitee(guardian.full_name, guardian.phone, Role.objects.get(key="parent")),
        by=None,
    )
    account.status = SchoolAccount.Status.ACTIVE
    account.save()
    Guardian.objects.filter(pk=guardian.pk).update(account=account)
    return account


def test_leaving_ends_portal_access_when_no_other_child(admin, classes):
    kwame = _enroll(admin, classes)
    efua = _enroll(admin, classes, first_name="Efua", gender="female")
    account = _active_parent(Guardian.objects.get())
    today = timezone.localdate().isoformat()

    left = admin.post(
        f"{API}/students/{kwame['id']}/leave/",
        {"reason": "transfer", "last_day": today, "new_school": "Achimota"},
        format="json",
    )
    assert left.status_code == 200, left.json()
    assert left.json()["status"] == "transferred"
    account.refresh_from_db()
    assert account.status == "active"  # Efua is still here

    admin.post(
        f"{API}/students/{efua['id']}/leave/",
        {"reason": "withdrawn", "last_day": today},
        format="json",
    )
    account.refresh_from_db()
    assert account.status == "suspended"

    restored = admin.post(f"{API}/students/{efua['id']}/restore/")
    assert restored.json()["status"] == "active"
    readonly = admin.patch(f"{API}/students/{kwame['id']}/", {"house": "X"}, format="json")
    assert readonly.json()["code"] == "read_only"


def test_a_transfer_needs_the_new_school(admin, classes):
    student = _enroll(admin, classes)
    response = admin.post(
        f"{API}/students/{student['id']}/leave/",
        {"reason": "transfer", "last_day": "2026-12-01"},
        format="json",
    )
    assert response.status_code == 400 and "new_school" in response.json()


def test_link_and_unlink_guardians(admin, classes):
    student = _enroll(admin, classes)
    linked = admin.post(
        f"{API}/students/{student['id']}/guardians/",
        {
            "new": {"full_name": "Kofi Asante", "phone": "024 412 3456"},
            "relationship": "Father",
            "is_primary": True,
        },
        format="json",
    )
    assert linked.status_code == 201, linked.json()
    links = admin.get(f"{API}/students/{student['id']}/guardians/").json()
    assert [(x["guardian"]["full_name"], x["is_primary"]) for x in links] == [
        ("Kofi Asante", True),
        ("Akosua Asante", False),
    ]
    again = admin.post(
        f"{API}/students/{student['id']}/guardians/",
        {"guardian": links[0]["guardian"]["id"]},
        format="json",
    )
    assert again.json()["code"] == "already_linked"
    gone = admin.delete(f"{API}/students/{student['id']}/guardians/{links[0]['id']}/")
    assert gone.status_code == 204
    assert StudentGuardian.objects.get().is_primary is True  # Akosua becomes primary


# --- data scopes ------------------------------------------------------------------------------


def test_a_teacher_sees_only_their_classes(admin, classes, member, sign_in):
    _enroll(admin, classes)  # Primary 5A
    other = _enroll(admin, classes, first_name="Yaw", school_class=str(classes["JHS 1A"].public_id))
    teacher = member("teacher", name="Kofi Mensah")
    Staff.objects.create(
        staff_id="ST-900",
        first_name="Kofi",
        last_name="Mensah",
        phone="+233244000001",
        account=teacher,
    )
    classes["Primary 5A"].class_teacher = teacher
    classes["Primary 5A"].save()

    client = sign_in(teacher)
    names = [r["full_name"] for r in client.get(f"{API}/students/").json()["results"]]
    assert names == ["Kwame Asante"]
    assert client.get(f"{API}/students/{other['id']}/").status_code == 404
    assert client.post(f"{API}/students/", _student(classes), format="json").status_code == 403
    assert len(client.get(f"{API}/guardians/").json()["results"]) == 1


def test_a_parent_sees_only_their_children(admin, classes, sign_in):
    _enroll(admin, classes)
    _enroll(
        admin,
        classes,
        first_name="Yaw",
        guardians=[{"new": {"full_name": "Other Parent", "phone": "020 123 4567"}}],
    )
    account = _active_parent(Guardian.objects.get(full_name="Akosua Asante"))
    account.user.set_password("Northbridge#2026")
    account.user.save()
    client = sign_in(account)
    names = [r["full_name"] for r in client.get(f"{API}/students/").json()["results"]]
    assert names == ["Kwame Asante"]


# --- staff ------------------------------------------------------------------------------------


def test_add_staff_with_a_role_sends_an_invitation(admin, sms_outbox):
    response = admin.post(
        f"{API}/staff/",
        {
            "title": "Mr.",
            "first_name": "Kofi",
            "last_name": "Mensah",
            "phone": "024 412 3456",
            "email": "k.mensah@northbridge.edu.gh",
            "ghana_card_number": "GHA123456789-0",
            "role": "teacher",
            "extra_permissions": {"fees": ["view"]},
        },
        format="json",
    )
    assert response.status_code == 201, response.json()
    body = response.json()
    assert body["staff_id"] == "ST-001"
    assert body["ghana_card_number"] == "GHA-123456789-0"  # admins see it in full
    assert body["account"]["status"] == "invited"
    assert body["permissions"]["effective"]["fees"] == ["view"]
    assert sms_outbox[-1].recipients == ["+233244123456"]
    counts = admin.get(f"{API}/staff/counts/").json()
    assert counts["staff"] == 1 and counts["invitations"] == 1


def test_staff_without_an_account_then_former(admin, member):
    created = admin.post(
        f"{API}/staff/",
        {
            "first_name": "Abena",
            "last_name": "Boateng",
            "phone": "020 111 2222",
            "staff_type": "non_teaching",
            "position": "Bursar",
        },
        format="json",
    ).json()
    assert created["account"] is None
    person = Staff.objects.get(public_id=created["id"])
    teacher = member("teacher")
    Staff.objects.filter(pk=person.pk).update(account=teacher)

    gone = admin.post(
        f"{API}/staff/{created['id']}/status/", {"status": "former"}, format="json"
    ).json()
    assert gone["status"] == "former"
    teacher.refresh_from_db()
    assert teacher.status == SchoolAccount.Status.SUSPENDED
    assert admin.get(f"{API}/staff/?tab=former").json()["count"] == 1
    assert admin.get(f"{API}/staff/").json()["count"] == 0


def test_staff_export_is_csv(admin):
    admin.post(
        f"{API}/staff/",
        {"first_name": "=Bad", "last_name": "Name", "phone": "020 111 2222"},
        format="json",
    )
    response = admin.get(f"{API}/staff/export/")
    assert response["Content-Type"].startswith("text/csv")
    text = response.content.decode("utf-8-sig")
    assert "'=Bad" in text  # formulas are neutralised


# --- subjects & assignments -------------------------------------------------------------------


def test_subject_template_and_teaching_assignments(admin, classes):
    applied = admin.post(f"{API}/subjects/template/", {"key": "ghana_basic"}, format="json").json()
    codes = {s["code"] for s in applied["results"]}
    assert {"MTH", "ENG", "SOC", "CTC"} <= codes
    assert "OWP" not in codes  # Our World Our People stops at Primary 3
    ctc = next(s for s in applied["results"] if s["code"] == "CTC")
    assert [lvl["name"] for lvl in ctc["levels"]] == ["JHS 1"]

    table = admin.get(f"{API}/subjects/assignments/?class={classes['JHS 1A'].public_id}").json()
    assert table["results"] and all(r["teacher"] is None for r in table["results"])
    assert table["attention"][0]["kind"] == "no_teacher"

    teacher = Staff.objects.create(
        staff_id="ST-010", first_name="Yaw", last_name="Boateng", phone="+233244000002"
    )
    row = table["results"][0]
    saved = admin.put(
        f"{API}/subjects/assignments/",
        [{"id": row["id"], "teacher": str(teacher.public_id)}],
        format="json",
    )
    assert saved.json() == {"saved": 1}
    teacher.status = "on_leave"
    teacher.save()
    again = admin.get(f"{API}/subjects/assignments/?teacher={teacher.public_id}").json()
    assert again["attention"][0]["kind"] == "teacher_away"
    profile = admin.get(f"{API}/staff/{teacher.public_id}/").json()
    assert profile["load"]["classes"] == 1


def test_subject_codes_are_unique(admin, classes):
    first = admin.post(
        f"{API}/subjects/",
        {"code": "mth", "name": "Maths", "levels": [str(classes["JHS 1A"].level.public_id)]},
        format="json",
    )
    assert first.status_code == 201 and first.json()["code"] == "MTH"
    assert first.json()["classes"] == 1
    clash = admin.post(f"{API}/subjects/", {"code": "MTH", "name": "Other"}, format="json")
    assert clash.json()["code"] == "code_taken"
    assert clash.json()["field_errors"] == {"code": ["Another subject has this code."]}
    blank = admin.post(f"{API}/subjects/", {"code": "", "name": "Other"}, format="json").json()
    assert blank["code"] == "validation_error" and "code" in blank["field_errors"]


def test_a_class_with_students_cannot_be_deleted(admin, classes):
    _enroll(admin, classes)
    response = admin.delete(f"{API}/academics/classes/{classes['Primary 5A'].public_id}/")
    assert response.status_code == 409 and response.json()["code"] == "has_students"


# --- import -----------------------------------------------------------------------------------

CSV = (
    "Name,DOB,Sex,Class,Parent,Parent Tel,House\n"
    "Kwame Asante,12/03/2015,M,P5 A,Akosua Asante,0551207781,Aggrey\n"
    "Efua Mensah,04/01/2016,F,P5 D,Kofi Mensah,0244123456,\n"
    "Yaw Boateng,,M,JHS 1A,,,\n"
)


def test_import_students(admin, classes):
    upload = admin.post(
        f"{API}/students/import/",
        {"file": SimpleUploadedFile("students.csv", CSV.encode(), content_type="text/csv")},
        format="multipart",
    )
    assert upload.status_code == 201, upload.json()
    summary = upload.json()
    assert summary["rows"] == 3 and summary["ready"] == 1 and summary["need_fix"] == 2
    statuses = {c["header"]: (c["field"], c["status"]) for c in summary["columns"]}
    assert statuses["Name"] == ("full_name", "matched")
    assert statuses["Class"] == ("class", "check")
    problems = {r["row"]: r["problem"] for r in summary["rows_to_fix"]}
    assert problems == {3: "Class not found", 4: "Missing date of birth"}

    fixed = admin.post(
        f"{API}/students/import/{summary['id']}/",
        {"fixes": [{"row": 3, "column": 3, "value": "P5 B"}], "skip_rows": [4]},
        format="json",
    ).json()
    assert fixed["ready"] == 2 and fixed["need_fix"] == 0 and fixed["new_guardians"] == 2

    run = admin.post(f"{API}/students/import/{summary['id']}/run/")
    assert run.status_code == 202
    done = admin.get(f"{API}/students/import/{summary['id']}/").json()
    assert done["status"] == "imported" and done["result"]["imported"] == 2
    kwame = Student.objects.get(first_name="Kwame")
    assert kwame.house == "Aggrey" and kwame.date_of_birth == date(2015, 3, 12)
    assert kwame.guardian_links.get().guardian.phone == "+233551207781"

    again = admin.post(f"{API}/students/import/{summary['id']}/run/")
    assert again.json()["code"] == "import_done"


def test_import_rejects_old_excel_files(admin, classes):
    response = admin.post(
        f"{API}/students/import/",
        {"file": SimpleUploadedFile("old.xls", b"\xd0\xcf\x11\xe0junk")},
        format="multipart",
    )
    assert response.status_code == 400 and response.json()["code"] == "invalid_file"


def test_student_export(admin, classes):
    _enroll(admin, classes)
    response = admin.get(f"{API}/students/export/")
    text = response.content.decode("utf-8-sig")
    assert "Kwame" in text and "Primary 5A" in text and "055 120 7781" in text


def test_changing_one_persons_permissions(admin, member, sign_in):
    """G4: give or take away single permissions on top of the role, from the Access tab."""
    teacher = member("teacher", name="Kojo Mensah")
    person = Staff.objects.create(
        staff_id="ST-9", first_name="Kojo", last_name="Mensah", account=teacher
    )
    changed = admin.patch(
        f"{API}/staff/{person.public_id}/",
        {"extra_permissions": {"fees": ["view"]}, "removed_permissions": {"guardians": ["view"]}},
        format="json",
    )
    assert changed.status_code == 200, changed.json()
    effective = changed.json()["permissions"]["effective"]
    assert effective["fees"] == ["view"] and "guardians" not in effective
    # Read on every request: it applies from their next page, with no sign-out.
    assert SchoolAccount.objects.get(pk=teacher.pk).permission_map()["fees"] == ["view"]

    head = member("school_admin", name="Ama Owusu")
    own = Staff.objects.create(staff_id="ST-8", first_name="Ama", last_name="Owusu", account=head)
    mine = sign_in(head).patch(
        f"{API}/staff/{own.public_id}/", {"extra_permissions": {}}, format="json"
    )
    assert mine.json()["code"] == "own_permissions"


def test_the_students_list_shows_attendance_and_fees(admin, classes, member, sign_in):
    """G4: this term's attendance rate and what's owing, for the people who may see them."""
    _enroll(admin, classes)
    listed = admin.get(f"{API}/students/").json()
    row = listed["results"][0]
    assert listed["columns"]["attendance"] is True
    assert "attendance_rate" in row and row["attendance_rate"] is None  # no registers yet
    if listed["columns"]["fees"]:
        assert row["fees_balance"] == "0.00"
    else:
        assert row["fees_balance"] is None
    # A teacher never gets the fees column.
    teacher = sign_in(member("teacher", name="Kojo Mensah"))
    assert teacher.get(f"{API}/students/").json()["columns"]["fees"] is False


def test_guardian_routes_cannot_edit_the_student(admin, classes, member, sign_in):
    """Security review: students/<id>/guardians/ inherited PATCH from the student view with no
    permission listed for it, so anyone who could see the student could change them."""
    student = _enroll(admin, classes)
    teacher = sign_in(member("teacher", name="Kojo Mensah"))
    for client in (teacher, admin):
        refused = client.patch(
            f"{API}/students/{student['id']}/guardians/", {"first_name": "Changed"}, format="json"
        )
        assert refused.status_code == 405
    assert Student.objects.get(public_id=student["id"]).first_name == "Kwame"

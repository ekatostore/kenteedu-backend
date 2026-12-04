"""Exams API against the test school database: assessments, the gradebook and its checks,
approval, report cards (positions, publishing, PDFs, parents) and the exam timetable."""

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.academics.models import ClassSubject, GradingScale, Subject
from apps.exams.models import GradeSheet
from apps.exams.services import papers
from apps.notifications.models import Notification
from apps.people.models import Enrollment, Guardian, Staff, Student, StudentGuardian
from apps.timetable.services import term_for

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])

API = "/api/v1/exams"
GES = [
    ("1", 80, 100, "Excellent", "Highest"),
    ("2", 70, 79, "Very good", "Higher"),
    ("3", 60, 69, "Good", "High"),
    ("4", 50, 59, "Needs support", "High average"),
    ("5", 40, 49, "Average", "Average"),
    ("6", 0, 39, "Below average", "Below average"),
]


@pytest.fixture
def setup(classes, year, member):
    """JHS 1A: Efua, Nii and Yaw; Maths (Mr Mensah, who is also class teacher) and English
    (Ms Ofori); the GES scale (class 30, exam 70)."""
    scale = GradingScale.objects.create(
        name="GES Basic", class_score_weight=30, exam_weight=70, is_default=True
    )
    for grade, low, high, remark, meaning in GES:
        scale.bands.create(grade=grade, low=low, high=high, remark=remark, interpretation=meaning)
    jhs = classes["JHS 1A"]
    accounts = {
        "Mensah": member("teacher", name="Kojo Mensah"),
        "Ofori": member("teacher", name="Adwoa Ofori"),
    }
    first_names = {"Mensah": "Kojo", "Ofori": "Adwoa"}
    staff = {
        name: Staff.objects.create(
            staff_id=f"ST-{i}",
            first_name=first_names[name],
            last_name=name,
            phone=f"+23324400000{i}",
            account=accounts[name],
        )
        for i, name in enumerate(accounts, start=1)
    }
    jhs.class_teacher = accounts["Mensah"]
    jhs.save()
    subjects = {
        "MTH": Subject.objects.create(code="MTH", name="Mathematics"),
        "ENG": Subject.objects.create(code="ENG", name="English Language"),
    }
    ClassSubject.objects.create(school_class=jhs, subject=subjects["MTH"], teacher=staff["Mensah"])
    ClassSubject.objects.create(school_class=jhs, subject=subjects["ENG"], teacher=staff["Ofori"])
    pupils = {}
    for i, (first, last) in enumerate([("Efua", "Boateng"), ("Nii", "Lartey"), ("Yaw", "Darko")]):
        student = Student.objects.create(
            admission_number=f"NB-2024-019{i}",
            first_name=first,
            last_name=last,
            gender="male",
            admission_date=year.starts_on,
        )
        Enrollment.objects.create(
            student=student, year=year, school_class=jhs, enrolled_on=year.starts_on
        )
        pupils[first] = student
    return {
        "class": jhs,
        "subjects": subjects,
        "accounts": accounts,
        "staff": staff,
        "pupils": pupils,
        "scale": scale,
    }


@pytest.fixture
def admin(member, sign_in):
    return sign_in(member("school_admin", name="Ama Owusu"))


@pytest.fixture
def assessments(admin, setup):
    made = {}
    for name, kind, component, max_score in [
        ("Test 1", "class_test", "class", 10),
        ("Test 2", "class_test", "class", 10),
        ("Project", "project", "class", 10),
        ("Exam", "exam", "exam", 70),
    ]:
        response = admin.post(
            f"{API}/assessments/",
            {
                "name": name,
                "kind": kind,
                "component": component,
                "max_score": max_score,
                "classes": [str(setup["class"].public_id)],
            },
            format="json",
        )
        assert response.status_code == 201, response.json()
        made[name] = response.json()
    return made


def _sheet(setup, code="MTH"):
    return {
        "school_class": str(setup["class"].public_id),
        "subject": str(setup["subjects"][code].public_id),
    }


def _scores(setup, assessments, table, code="MTH"):
    scores = []
    for first, values in table.items():
        for name, value in zip(("Test 1", "Test 2", "Project", "Exam"), values, strict=True):
            if value is None:
                continue
            mark = value if isinstance(value, str) else ""
            scores.append(
                {
                    "student": str(setup["pupils"][first].public_id),
                    "assessment": assessments[name]["id"],
                    "value": None if mark else value,
                    "mark": mark,
                }
            )
    return {**_sheet(setup, code), "scores": scores}


FULL = {"Efua": (9, 9, 9, 64), "Nii": (7, 7, 8, 55), "Yaw": (6, 7, 7, 40)}


def _submit(client, setup, assessments, table=FULL, code="MTH"):
    saved = client.put(f"{API}/gradebook/", _scores(setup, assessments, table, code), format="json")
    assert saved.status_code == 200, saved.json()
    submitted = client.post(f"{API}/gradebook/submit/", _sheet(setup, code), format="json")
    assert submitted.status_code == 200, submitted.json()
    return submitted.json()


# --- assessments --------------------------------------------------------------------------------


def test_assessments_and_progress(admin, setup, assessments):
    listed = admin.get(f"{API}/assessments/").json()
    assert listed["weights"] == {"class": 30, "exam": 70}
    rows = {r["name"]: r for r in listed["results"]}
    assert rows["Test 1"]["progress"] == {"scored": 0, "expected": 6}  # 3 students × 2 subjects
    assert rows["Exam"]["status"] == "grading"
    assert rows["Exam"]["classes_label"] == "All JHS"  # JHS 1A is the only JHS class
    one = admin.post(
        f"{API}/assessments/",
        {
            "name": "Science project",
            "component": "none",
            "weight": 10,
            "classes": [str(setup["class"].public_id)],
        },
        format="json",
    )
    assert one.status_code == 400  # "doesn't count" can't have a weight


def test_teachers_only_set_assessments_for_their_classes(setup, classes, sign_in):
    teacher = sign_in(setup["accounts"]["Ofori"])
    jhs = str(setup["class"].public_id)
    english = str(setup["subjects"]["ENG"].public_id)
    own = teacher.post(
        f"{API}/assessments/",
        {
            "name": "Spelling quiz",
            "kind": "quiz",
            "component": "none",
            "subject": english,
            "classes": [jhs],
        },
        format="json",
    )
    assert own.status_code == 201, own.json()
    other = teacher.post(
        f"{API}/assessments/",
        {
            "name": "Quiz",
            "kind": "quiz",
            "component": "class",
            "subject": english,
            "classes": [str(classes["Primary 5A"].public_id)],
        },
        format="json",
    )
    assert other.status_code == 403


def test_teachers_set_class_work_for_the_subjects_they_teach(admin, setup, sign_in):
    """Ms Ofori teaches English in JHS 1A; Mr Mensah teaches Maths there and is its class
    teacher. Exams stay with admins; nobody sets work for a subject they don't teach."""
    jhs = str(setup["class"].public_id)
    english = str(setup["subjects"]["ENG"].public_id)
    maths = str(setup["subjects"]["MTH"].public_id)
    ofori = sign_in(setup["accounts"]["Ofori"])

    def post(client, **values):
        body = {"name": "Class test 1", "kind": "class_test", "component": "class"}
        return client.post(
            f"{API}/assessments/", {**body, "classes": [jhs], **values}, format="json"
        )

    options = ofori.get(f"{API}/options/").json()
    assert options["whole_school"] is False
    assert "exam" not in {k["key"] for k in options["kinds"]}
    assert {c["key"] for c in options["components"]} == {"class", "none"}
    assert options["teaching"] == [
        {
            "subject": {"id": english, "name": "English Language"},
            "classes": [{"id": jhs, "name": "JHS 1A"}],
        }
    ]
    assert admin.get(f"{API}/options/").json()["teaching"] == []

    assert post(ofori, kind="exam", component="exam", subject=english).json()["code"] == (
        "class_work_only"
    )
    assert post(ofori, component="exam", subject=english).status_code == 403
    assert post(ofori).status_code == 400  # every subject: no
    assert post(ofori, subject=maths).status_code == 403  # Maths isn't hers
    # The class teacher doesn't set English work either: only its subject teacher does.
    assert post(sign_in(setup["accounts"]["Mensah"]), subject=english).status_code == 403

    made = post(ofori, subject=english, max_score=20)
    assert made.status_code == 201, made.json()
    test = made.json()
    assert test["can_change"] is True
    exam = admin.post(
        f"{API}/assessments/",
        {"name": "End of term", "kind": "exam", "component": "exam", "classes": [jhs]},
        format="json",
    ).json()
    listed = {r["id"]: r for r in ofori.get(f"{API}/assessments/").json()["results"]}
    assert listed[exam["id"]]["can_change"] is False
    assert listed[test["id"]]["can_change"] is True
    sheet = ofori.get(f"{API}/gradebook/", {"school_class": jhs, "subject": english}).json()
    assert test["id"] in [c["id"] for c in sheet["columns"]]
    assert sheet["can_edit"] is True
    # Not her exam to change into one.
    changed = ofori.patch(f"{API}/assessments/{test['id']}/", {"component": "exam"}, format="json")
    assert changed.status_code == 403

    # Once English is submitted, she can't add or reshape work for it (a new name is fine).
    GradeSheet.objects.create(
        term=term_for(),
        school_class=setup["class"],
        subject=setup["subjects"]["ENG"],
        status=GradeSheet.Status.SUBMITTED,
    )
    late = post(ofori, name="Class test 2", subject=english)
    assert late.status_code == 409
    assert late.json()["code"] == "results_submitted"
    assert (
        ofori.patch(
            f"{API}/assessments/{test['id']}/", {"max_score": 30}, format="json"
        ).status_code
        == 409
    )
    assert (
        ofori.patch(
            f"{API}/assessments/{test['id']}/", {"name": "Class test A"}, format="json"
        ).status_code
        == 200
    )
    # She removes her own (no scores yet), never the exams office's.
    assert ofori.delete(f"{API}/assessments/{exam['id']}/").status_code == 403
    assert ofori.delete(f"{API}/assessments/{test['id']}/").status_code == 204


# --- gradebook ----------------------------------------------------------------------------------


def test_the_gradebook_works_out_totals_grades_and_warnings(setup, assessments, sign_in):
    teacher = sign_in(setup["accounts"]["Mensah"])
    blank = teacher.get(f"{API}/gradebook/", _sheet(setup)).json()
    assert [(c["name"], c["share"]) for c in blank["columns"]] == [
        ("Test 1", 10.0),
        ("Test 2", 10.0),
        ("Project", 10.0),
        ("Exam", 70.0),
    ]
    assert blank["can_edit"] is True

    table = {"Efua": (9, 9, 9, 64), "Nii": (7, 7, 12, 55), "Yaw": (6, 7, 7, None)}
    body = teacher.put(
        f"{API}/gradebook/", _scores(setup, assessments, table), format="json"
    ).json()
    rows = {r["student"]["full_name"]: r for r in body["rows"]}
    efua = rows["Efua Boateng"]
    assert (
        efua["class_part"],
        efua["exam_part"],
        efua["total"],
        efua["grade"],
        efua["remark"],
    ) == (27.0, 64.0, 91.0, "1", "Excellent")
    assert rows["Nii Lartey"]["remark"] == "Check score"
    assert rows["Yaw Darko"]["total"] is None and rows["Yaw Darko"]["remark"] == "Incomplete"
    assert body["problems"]["sentence"] == (
        "1 score is above the maximum (Nii Lartey · Project 12 / 10) and 1 score is missing."
    )
    assert body["summary"]["scored"] == 2

    refused = teacher.post(f"{API}/gradebook/submit/", _sheet(setup), format="json")
    assert refused.json()["code"] == "scores_over_max"
    fixed = {"Nii": (None, None, 8, None), "Yaw": (None, None, None, "absent")}
    body = teacher.put(
        f"{API}/gradebook/", _scores(setup, assessments, fixed), format="json"
    ).json()
    yaw = next(r for r in body["rows"] if r["student"]["full_name"] == "Yaw Darko")
    assert yaw["total"] == 20.0 and yaw["grade"] == "6"  # absent from the exam: 0
    submitted = teacher.post(f"{API}/gradebook/submit/", _sheet(setup), format="json").json()
    assert submitted["sheet"]["status"] == "submitted" and submitted["can_edit"] is False
    locked = teacher.put(f"{API}/gradebook/", _scores(setup, assessments, FULL), format="json")
    assert locked.json()["code"] == "sheet_locked"


def test_only_the_subject_teacher_enters_scores(setup, assessments, sign_in):
    """Ofori teaches English in JHS 1A; Mensah is its class teacher and teaches Maths."""
    ofori = sign_in(setup["accounts"]["Ofori"])
    # Another subject's gradebook isn't hers to see, let alone change.
    assert ofori.get(f"{API}/gradebook/", _sheet(setup)).status_code == 403
    response = ofori.put(f"{API}/gradebook/", _scores(setup, assessments, FULL), format="json")
    assert response.status_code == 403
    assert ofori.get(f"{API}/gradebook/", _sheet(setup, "ENG")).json()["can_edit"] is True
    mine = ofori.get(f"{API}/gradebook/classes/").json()["results"]
    assert [r["subject"]["name"] for r in mine] == ["English Language"]
    # The class teacher sees every subject of the class, and changes only their own.
    mensah = sign_in(setup["accounts"]["Mensah"])
    assert mensah.get(f"{API}/gradebook/", _sheet(setup, "ENG")).json()["can_edit"] is False
    theirs = mensah.get(f"{API}/gradebook/classes/").json()["results"]
    assert sorted(r["subject"]["name"] for r in theirs) == ["English Language", "Mathematics"]
    # Report cards are the class teacher's: Ofori can't open the class's or a student's.
    jhs = str(setup["class"].public_id)
    listed = ofori.get(f"{API}/report-cards/", {"school_class": jhs})
    assert listed.status_code == 403 and listed.json()["code"] == "not_class_teacher"
    efua = setup["pupils"]["Efua"].public_id
    assert ofori.get(f"{API}/report-cards/{efua}/").status_code == 404
    assert mensah.get(f"{API}/report-cards/", {"school_class": jhs}).status_code == 200


def test_import_scores_from_a_spreadsheet(setup, assessments, sign_in):
    teacher = sign_in(setup["accounts"]["Mensah"])
    csv = (
        "Admission number,Name,Test 1 /10,Exam /70,Homework\n"
        "NB-2024-0190,Efua Boateng,9,64,x\n"
        "nb-2024-0191,Nii Lartey,AB,ten\n"
        "NB-9999-0000,Stranger,5,50\n"
    )
    response = teacher.post(
        f"{API}/gradebook/import/",
        {
            **_sheet(setup),
            "file": SimpleUploadedFile("scores.csv", csv.encode(), content_type="text/csv"),
        },
        format="multipart",
    )
    assert response.status_code == 200, response.json()
    result = response.json()["import"]
    assert result["applied"] == 3 and result["unmatched_rows"] == [4]
    assert result["unknown_columns"] == ["Homework"]
    assert result["problems"] == ["Row 3: “ten” isn’t a score"]
    nii = next(r for r in response.json()["rows"] if r["student"]["full_name"] == "Nii Lartey")
    assert list(nii["scores"].values()) == [{"value": None, "mark": "absent"}]

    export = teacher.get(f"{API}/gradebook/export/", _sheet(setup))
    text = export.content.decode("utf-8-sig")
    assert "Test 1 /10" in text and "AB" in text


# --- approval -----------------------------------------------------------------------------------


def test_approval_send_back_and_approve(admin, setup, assessments, sign_in):
    teacher = sign_in(setup["accounts"]["Mensah"])
    assert teacher.get(f"{API}/approval/").status_code == 403
    _submit(teacher, setup, assessments, {**FULL, "Yaw": (6, 7, 7, None)})
    waiting = admin.get(f"{API}/approval/").json()
    assert waiting["counts"] == {
        "waiting": 1,
        "approved": 0,
        "returned": 0,
        "not_submitted": 1,
        "total": 2,
    }
    row = waiting["results"][0]
    assert row["teacher"] == "Kojo Mensah" and row["flags"] == [
        {"kind": "missing", "label": "1 missing score"}
    ]
    sheet_id = row["sheet"]["id"]

    back = admin.post(
        f"{API}/approval/{sheet_id}/return/", {"note": "Yaw's exam score?"}, format="json"
    )
    assert back.json()["status"] == "returned"
    told = Notification.objects.filter(recipient=setup["accounts"]["Mensah"].user).latest("pk")
    assert told.title == "Results sent back · Mathematics · JHS 1A"
    assert told.body == "Ama Owusu: Yaw's exam score?"
    assert told.link.startswith(f"/exams/gradebook?class={setup['class'].public_id}&subject=")
    again = teacher.get(f"{API}/gradebook/", _sheet(setup)).json()
    assert again["sheet"]["return_note"] == "Yaw's exam score?" and again["can_edit"] is True
    _submit(teacher, setup, assessments)
    approved = admin.post(f"{API}/approval/approve/", {"sheets": [sheet_id]}, format="json")
    assert approved.json() == {"approved": 1}
    assert GradeSheet.objects.get(public_id=sheet_id).status == "approved"
    told = Notification.objects.filter(recipient=setup["accounts"]["Mensah"].user).latest("pk")
    assert told.title == "Results approved · Mathematics · JHS 1A"

    reminded = admin.post(f"{API}/approval/remind/").json()
    assert reminded == {"teachers": 1, "sheets": 1}  # Ms Ofori's English
    assert admin.post(f"{API}/approval/remind/").json() == {"teachers": 0, "sheets": 0}


# --- report cards -------------------------------------------------------------------------------


def _all_approved(admin, setup, assessments, sign_in):
    _submit(sign_in(setup["accounts"]["Mensah"]), setup, assessments)
    english = {"Efua": (8, 8, 8, 60), "Nii": (9, 9, 9, 66), "Yaw": (5, 5, 5, 35)}
    _submit(sign_in(setup["accounts"]["Ofori"]), setup, assessments, english, "ENG")
    ids = [str(s.public_id) for s in GradeSheet.objects.all()]
    admin.post(f"{API}/approval/approve/", {"sheets": ids}, format="json")


def test_report_cards_positions_publishing_and_parents(
    admin, setup, assessments, sign_in, member, sms_outbox
):
    jhs = setup["class"]
    teacher = sign_in(setup["accounts"]["Mensah"])
    early = admin.post(
        f"{API}/report-cards/publish/", {"school_class": str(jhs.public_id)}, format="json"
    )
    assert early.status_code == 409 and early.json()["code"] == "results_not_approved"
    assert sorted(early.json()["subjects"]) == ["English Language", "Mathematics"]

    _all_approved(admin, setup, assessments, sign_in)
    listing = admin.get(f"{API}/report-cards/", {"school_class": str(jhs.public_id)}).json()
    assert listing["all_approved"] is True and listing["remarks_done"] == 0
    efua = setup["pupils"]["Efua"]
    remark = teacher.patch(
        f"{API}/report-cards/{efua.public_id}/",
        {"class_teacher_remark": "Efua has worked consistently.", "conduct": "Respectful"},
        format="json",
    )
    assert remark.status_code == 200, remark.json()
    head_only = teacher.patch(
        f"{API}/report-cards/{efua.public_id}/", {"head_remark": "Well done"}, format="json"
    )
    assert head_only.status_code == 403

    card = admin.get(f"{API}/report-cards/{efua.public_id}/").json()
    # Efua: (91 + 84) / 2 = 87.5; Nii: (77 + 93) / 2 = 85; Yaw: (60 + 50) / 2 = 55
    assert card["position"] == "1st of 3"
    assert card["average"] == 87.5
    assert [
        (s["subject"]["name"], s["total"], s["grade"], s["position"]) for s in card["subjects"]
    ] == [("Mathematics", 91.0, "1", "1st"), ("English Language", 84.0, "1", "2nd")]
    assert card["remarks"]["class_teacher_remark"] == "Efua has worked consistently."
    assert card["signatures"]["class_teacher"] == "Kojo Mensah"

    parent = member("parent", phone="+233207113020", email=None)
    mother = Guardian.objects.create(full_name="Ama Boateng", phone="+233207113020", account=parent)
    StudentGuardian.objects.create(student=efua, guardian=mother, is_primary=True)
    family = sign_in(parent)
    assert family.get(f"{API}/report-cards/{efua.public_id}/").status_code == 404

    before = len(sms_outbox)
    published = admin.post(
        f"{API}/report-cards/publish/", {"school_class": str(jhs.public_id)}, format="json"
    ).json()
    assert published == {"published": 3, "sms_queued": 1}
    assert "Efua's Term 1 report card is ready" in sms_outbox[before].message
    seen = family.get(f"{API}/report-cards/{efua.public_id}/").json()
    assert seen["status"] == "published"
    assert [
        c["student"]["full_name"] for c in family.get(f"{API}/report-cards/mine/").json()["results"]
    ] == ["Efua Boateng"]
    locked = teacher.patch(f"{API}/report-cards/{efua.public_id}/", {"conduct": "x"}, format="json")
    assert locked.json()["code"] == "card_published"

    one = family.get(f"{API}/report-cards/{efua.public_id}/pdf/")
    assert one["Content-Type"] == "application/pdf" and one.content.startswith(b"%PDF-")
    whole = admin.get(f"{API}/report-cards/pdf/", {"school_class": str(jhs.public_id)})
    assert whole.content.startswith(b"%PDF-")

    sheet = GradeSheet.objects.get(subject=setup["subjects"]["MTH"])
    blocked = admin.post(
        f"{API}/approval/{sheet.public_id}/return/", {"note": "Recheck"}, format="json"
    )
    assert blocked.json()["code"] == "report_cards_published"
    admin.post(
        f"{API}/report-cards/unpublish/", {"school_class": str(jhs.public_id)}, format="json"
    )
    assert (
        admin.post(
            f"{API}/approval/{sheet.public_id}/return/", {"note": "Recheck"}, format="json"
        ).status_code
        == 200
    )


def test_assessments_with_scores_cannot_be_deleted(admin, setup, assessments, sign_in):
    teacher = sign_in(setup["accounts"]["Mensah"])
    teacher.put(f"{API}/gradebook/", _scores(setup, assessments, FULL), format="json")
    response = admin.delete(f"{API}/assessments/{assessments['Exam']['id']}/")
    assert response.status_code == 409 and response.json()["code"] == "has_scores"
    progress = teacher.get(f"{API}/progress/").json()["results"]
    exam = next(r for r in progress if r["assessment"]["name"] == "Exam")
    assert (exam["scored"], exam["students"]) == (3, 3)


# --- exam timetable -----------------------------------------------------------------------------


def test_exam_timetable_clash_check_and_publishing(
    admin, setup, assessments, year, member, sign_in, school
):
    exam = assessments["Exam"]
    level = str(setup["class"].level.public_id)
    term = year.terms.get()
    day = term.ends_on.isoformat()
    first = admin.post(
        f"{API}/assessments/{exam['id']}/papers/",
        {
            "subject": str(setup["subjects"]["MTH"].public_id),
            "levels": [level],
            "date": day,
            "starts_at": "08:00",
            "ends_at": "10:00",
            "venue": "Main Hall",
            "invigilators": [str(setup["staff"]["Mensah"].public_id)],
        },
        format="json",
    )
    assert first.status_code == 201, first.json()
    clash = admin.post(
        f"{API}/assessments/{exam['id']}/papers/",
        {
            "subject": str(setup["subjects"]["ENG"].public_id),
            "levels": [level],
            "date": day,
            "starts_at": "09:00",
            "ends_at": "11:00",
        },
        format="json",
    ).json()
    assert clash["clashes"] == [
        f"JHS 1 has Mathematics and English Language at the same time "
        f"on {term.ends_on:%a} {term.ends_on.day} {term.ends_on:%b}."
    ]
    blocked = admin.post(f"{API}/assessments/{exam['id']}/publish-timetable/")
    assert blocked.json()["code"] == "has_clashes"
    admin.patch(
        f"{API}/papers/{clash['paper']['id']}/",
        {"starts_at": "11:00", "ends_at": "12:30"},
        format="json",
    )
    grid = admin.get(f"{API}/assessments/{exam['id']}/papers/", {"group": "jhs"}).json()
    assert grid["clash_check_passed"] is True
    assert [r["invigilators"] for r in grid["rows"]] == [["Mensah"], []]

    parent = sign_in(member("parent"))
    assert parent.get(f"{API}/assessments/{exam['id']}/papers/").status_code == 404
    assert admin.post(f"{API}/assessments/{exam['id']}/publish-timetable/").status_code == 200
    published = parent.get(f"{API}/assessments/{exam['id']}/papers/").json()
    assert published["papers"] == [] and len(published["rows"]) == 2
    teacher = sign_in(setup["accounts"]["Mensah"])
    assert teacher.post(f"{API}/assessments/{exam['id']}/publish-timetable/").status_code == 403

    # Mr Mensah invigilates Maths: he's told what, when and where, and sees it in the app.
    def bells(name):
        return list(
            Notification.objects.filter(
                recipient=setup["accounts"][name].user, event="academics.invigilation"
            ).order_by("pk")
        )

    told = bells("Mensah")
    assert len(told) == 1 and told[0].title == "You’re invigilating · Exam"
    when = f"{term.ends_on:%a} {term.ends_on.day} {term.ends_on:%b}"
    assert told[0].body == f"{when}, 08:00–10:00 · Mathematics (JHS 1) · Main Hall"
    assert told[0].link == f"/exams/timetable?assessment={exam['id']}"
    mine = teacher.get(f"{API}/assessments/{exam['id']}/papers/").json()["my_papers"]
    assert [p["subject"]["name"] for p in mine] == ["Mathematics"]
    assert bells("Ofori") == []

    # A change after publishing tells the paper's invigilators (new and old) only.
    admin.patch(
        f"{API}/papers/{clash['paper']['id']}/",
        {"invigilators": [str(setup["staff"]["Ofori"].public_id)]},
        format="json",
    )
    assert bells("Ofori")[-1].title == "Your invigilation changed · Exam"
    assert len(bells("Mensah")) == 1

    # The morning of the exam: one reminder each.
    assert papers.remind_today(school, today=term.ends_on) == 2
    assert bells("Mensah")[-1].title == "Invigilating today · 08:00 Mathematics"
    papers.remind_today(school, today=term.ends_on)
    assert len(bells("Mensah")) == 2
    assert papers.remind_today(school, today=term.starts_on) == 0


# --- offline sync (P1) ------------------------------------------------------------------------


def test_offline_scores_keep_what_someone_else_entered(admin, setup, assessments, sign_in):
    teacher = sign_in(setup["accounts"]["Mensah"])
    efua, nii = (str(setup["pupils"][n].public_id) for n in ("Efua", "Nii"))
    test1 = assessments["Test 1"]["id"]
    teacher.put(
        f"{API}/gradebook/",
        {**_sheet(setup), "scores": [{"student": efua, "assessment": test1, "value": 6}]},
        format="json",
    )
    # While the phone is offline, the head corrects Efua's score.
    admin.put(
        f"{API}/gradebook/",
        {**_sheet(setup), "scores": [{"student": efua, "assessment": test1, "value": 8}]},
        format="json",
    )
    # The phone comes back with its changes, each with what it saw before.
    body = teacher.put(
        f"{API}/gradebook/",
        {
            **_sheet(setup),
            "scores": [
                {"student": efua, "assessment": test1, "value": 7, "base_value": 6},
                {"student": nii, "assessment": test1, "value": 5, "base_value": None},
            ],
        },
        format="json",
    ).json()
    assert [
        (c["student_name"], c["yours"]["value"], c["theirs"]["value"]) for c in body["conflicts"]
    ] == [("Efua Boateng", 7, 8.0)]
    assert body["conflicts"][0]["by"] == "Ama Owusu"
    # Nii's score had no conflict and was saved; Efua keeps the head's 8 until the teacher
    # chooses "Keep mine" (sent without a base).
    again = teacher.put(
        f"{API}/gradebook/",
        {
            **_sheet(setup),
            "scores": [
                {"student": efua, "assessment": test1, "value": 7},
                # The same change sent twice is no conflict.
                {"student": nii, "assessment": test1, "value": 5, "base_value": None},
            ],
        },
        format="json",
    ).json()
    assert again["conflicts"] == []
    rows = {r["student"]["full_name"]: r for r in again["rows"]}
    assert rows["Efua Boateng"]["scores"][test1]["value"] == 7
    assert rows["Nii Lartey"]["scores"][test1]["value"] == 5

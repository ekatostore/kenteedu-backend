"""Documents against the test school database: the library and who sees what, parents'
uploads and the office's review, staff files and expiry reminders, downloads and the
Recycle bin taking the file with it."""

from datetime import date, timedelta
from pathlib import Path

import pytest
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from apps.documents import services
from apps.documents.models import Document
from apps.notifications.models import Notification
from apps.people.models import Enrollment, Guardian, Staff, Student, StudentGuardian
from apps.school.services import recycle_bin

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])

API = "/api/v1/documents"
PDF = b"%PDF-1.4\n% a tiny test file\n"


def pdf(name="file.pdf"):
    return SimpleUploadedFile(name, PDF, content_type="application/pdf")


@pytest.fixture
def setup(school, classes, year, member, settings, tmp_path):
    """Documents on, files in a temporary folder. Efua's mother has the app; Kofi is someone
    else's child. Mr Asare and Mrs Mensah teach."""
    settings.DOCUMENTS_STORAGE = "file"
    settings.DOCUMENTS_DIR = str(tmp_path)
    school.allowed_modules = [*school.allowed_modules, "documents"]
    school.save(update_fields=["allowed_modules"])
    cache.clear()
    accounts = {
        "admin": member("school_admin", name="Ama Owusu"),
        "teacher": member("teacher", name="Kojo Asare"),
        "other": member("teacher", name="Grace Mensah"),
        "parent": member("parent", name="Akosua Boateng", email=None, phone="+233244111222"),
    }
    teacher = Staff.objects.create(
        staff_id="ST-10", first_name="Kojo", last_name="Asare", account=accounts["teacher"]
    )
    Staff.objects.create(
        staff_id="ST-11", first_name="Grace", last_name="Mensah", account=accounts["other"]
    )
    students = {}
    for i, first in enumerate(["Efua", "Kofi"], start=1):
        student = Student.objects.create(
            admission_number=f"NB-2026-00{i}",
            first_name=first,
            last_name="Boateng" if first == "Efua" else "Mensah",
            gender="female",
            date_of_birth=date(2012, 1, i),
            admission_date=year.starts_on,
        )
        Enrollment.objects.create(
            student=student, year=year, school_class=classes["JHS 1A"], enrolled_on=year.starts_on
        )
        students[first] = student
    mother = Guardian.objects.create(
        full_name="Akosua Boateng", phone="+233244111222", account=accounts["parent"]
    )
    StudentGuardian.objects.create(student=students["Efua"], guardian=mother, is_primary=True)
    return {"accounts": accounts, "teacher": teacher, "students": students, "dir": tmp_path}


def _upload(client, **fields):
    body = {"file": fields.pop("file", None) or pdf(), **fields}
    return client.post(f"{API}/", body, format="multipart")


def test_the_library_and_who_sees_what(setup, sign_in, settings):
    admin = sign_in(setup["accounts"]["admin"])
    folder = admin.post(f"{API}/folders/", {"name": "Policies"}, format="json").json()
    assert admin.post(f"{API}/folders/", {"name": "policies"}, format="json").status_code == 409
    for_parents = _upload(
        admin,
        owner="library",
        title="Visiting day rules",
        category="policy",
        audience="parents",
        folder=folder["id"],
    )
    assert for_parents.status_code == 201, for_parents.json()
    _upload(admin, owner="library", title="Staff handbook", category="handbook", audience="staff")
    bad = _upload(
        admin, owner="library", file=SimpleUploadedFile("notes.pdf", b"just text"), title="X"
    )
    assert bad.json()["code"] == "invalid_file"

    parent = sign_in(setup["accounts"]["parent"])
    teacher = sign_in(setup["accounts"]["teacher"])
    assert [d["title"] for d in parent.get(f"{API}/").json()["results"]] == ["Visiting day rules"]
    assert [d["title"] for d in teacher.get(f"{API}/").json()["results"]] == ["Staff handbook"]
    assert teacher.post(f"{API}/folders/", {"name": "Mine"}, format="json").status_code == 403
    assert _upload(teacher, owner="library", title="X").status_code == 403

    got = parent.get(f"{API}/{for_parents.json()['id']}/download/")
    assert got.status_code == 200 and got.content == PDF
    assert got["Content-Disposition"].startswith("attachment;")
    assert admin.delete(f"{API}/folders/{folder['id']}/").json()["code"] == "has_documents"

    settings.DOCUMENTS_STORAGE = ""
    assert _upload(admin, owner="library", title="Y").json()["code"] == "storage_off"


def test_parents_upload_and_the_office_reviews(setup, sign_in):
    efua, kofi = setup["students"]["Efua"], setup["students"]["Kofi"]
    parent = sign_in(setup["accounts"]["parent"])
    assert _upload(parent, owner="student", student=str(kofi.public_id)).status_code == 403
    sent = _upload(
        parent,
        owner="student",
        student=str(efua.public_id),
        category="birth_certificate",
        file=pdf("efua-birth-cert.pdf"),
    ).json()
    assert sent["status"] == "waiting" and sent["title"] == "efua-birth-cert"
    office = Notification.objects.filter(recipient=setup["accounts"]["admin"].user).latest("pk")
    assert office.title == "Document to review · Efua Boateng"

    admin = sign_in(setup["accounts"]["admin"])
    assert admin.get(f"{API}/", {"show": "review"}).json()["count"] == 1
    _upload(admin, owner="student", student=str(efua.public_id), title="Office note")
    shared = _upload(
        admin,
        owner="student",
        student=str(efua.public_id),
        title="Transfer letter",
        category="transfer_letter",
        shared_with_family="true",
    )
    assert shared.status_code == 201
    accepted = admin.post(
        f"{API}/{sent['id']}/review/", {"decision": "accept"}, format="json"
    ).json()
    assert accepted["status"] == "accepted"
    told = Notification.objects.filter(recipient=setup["accounts"]["parent"].user).latest("pk")
    assert told.title == "efua-birth-cert was accepted"
    again = admin.post(f"{API}/{sent['id']}/review/", {"decision": "reject"}, format="json")
    assert again.status_code == 409

    mine = parent.get(f"{API}/", {"show": "student"}).json()["results"]
    assert {d["title"] for d in mine} == {"efua-birth-cert", "Transfer letter"}
    teacher = sign_in(setup["accounts"]["teacher"])
    assert teacher.get(f"{API}/", {"show": "student"}).json()["count"] == 0


def test_staff_files_and_expiry_reminders(setup, sign_in, school):
    admin = sign_in(setup["accounts"]["admin"])
    teacher_id = str(setup["teacher"].public_id)
    soon = (timezone.localdate() + timedelta(days=20)).isoformat()
    made = _upload(
        admin,
        owner="staff",
        staff=teacher_id,
        title="Teaching licence",
        category="licence",
        expires_on=soon,
    )
    assert made.status_code == 201, made.json()
    teacher = sign_in(setup["accounts"]["teacher"])
    other = sign_in(setup["accounts"]["other"])
    assert [d["title"] for d in teacher.get(f"{API}/", {"show": "mine"}).json()["results"]] == [
        "Teaching licence"
    ]
    assert other.get(f"{API}/", {"show": "staff"}).json()["count"] == 0
    assert other.get(f"{API}/{made.json()['id']}/").status_code == 404
    assert _upload(teacher, owner="staff", staff=teacher_id).status_code == 403

    assert services.remind_expiring(school) == 1
    assert services.remind_expiring(school) == 0
    for who in ("admin", "teacher"):
        bell = Notification.objects.filter(recipient=setup["accounts"][who].user).latest("pk")
        assert bell.title.startswith("Expires") and "Teaching licence" in bell.title
    later = timezone.localdate() + timedelta(days=20)
    assert services.remind_expiring(school, today=later) == 1  # the day it expires
    bell = Notification.objects.filter(recipient=setup["accounts"]["teacher"].user).latest("pk")
    assert bell.title == "Expired · Teaching licence"

    # A new date starts the reminders again.
    admin.patch(
        f"{API}/{made.json()['id']}/",
        {"expires_on": (timezone.localdate() + timedelta(days=400)).isoformat()},
        format="json",
    )
    assert Document.objects.get(public_id=made.json()["id"]).expiry_told == ""


def test_deleting_for_good_takes_the_file(setup, sign_in):
    admin = sign_in(setup["accounts"]["admin"])
    made = _upload(admin, owner="library", title="Old circular", category="circular").json()
    document = Document.objects.get(public_id=made["id"])
    path = Path(setup["dir"]) / document.storage_key
    assert path.exists()
    assert admin.delete(f"{API}/{made['id']}/").status_code == 204
    assert admin.get(f"{API}/{made['id']}/").status_code == 404
    outcome = recycle_bin.purge([f"document:{made['id']}"], by=setup["accounts"]["admin"].user)
    assert outcome.done == [f"document:{made['id']}"]
    assert not path.exists()

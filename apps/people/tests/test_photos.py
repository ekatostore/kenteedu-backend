"""Student and staff photos: upload (checked, squared, made a small JPEG), the profile's
address for it, who may change it, and removing it."""

import io
from datetime import date

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.people.models import Enrollment, Staff, Student

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])


def _png(width=1200, height=800) -> SimpleUploadedFile:
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (width, height), (200, 120, 40)).save(out, "PNG")
    return SimpleUploadedFile("me.png", out.getvalue(), content_type="image/png")


@pytest.fixture
def efua(classes, year):
    student = Student.objects.create(
        admission_number="NB-2026-001",
        first_name="Efua",
        last_name="Boateng",
        gender="female",
        date_of_birth=date(2012, 1, 1),
        admission_date=year.starts_on,
    )
    Enrollment.objects.create(
        student=student, year=year, school_class=classes["JHS 1A"], enrolled_on=year.starts_on
    )
    return student


def test_student_photos(efua, member, sign_in, settings, tmp_path):
    from PIL import Image

    settings.DOCUMENTS_STORAGE = "file"
    settings.DOCUMENTS_DIR = str(tmp_path)
    admin = sign_in(member("school_admin"))
    url = f"/api/v1/students/{efua.public_id}/photo/"
    bad = admin.post(url, {"file": SimpleUploadedFile("x.png", b"not a photo")}, format="multipart")
    assert bad.json()["code"] == "invalid_file"
    made = admin.post(url, {"file": _png()}, format="multipart")
    assert made.status_code == 200, made.json()
    assert made.json()["photo"].startswith(url)
    profile = admin.get(f"/api/v1/students/{efua.public_id}/").json()
    assert profile["photo"] == made.json()["photo"]

    got = admin.get(url)
    assert got.status_code == 200 and got["Content-Type"] == "image/jpeg"
    assert Image.open(io.BytesIO(got.content)).size == (480, 480)

    teacher = sign_in(member("teacher"))
    assert teacher.post(url, {"file": _png()}, format="multipart").status_code == 403
    assert admin.delete(url).status_code == 204
    assert admin.get(url).status_code == 404
    assert list(tmp_path.rglob("*.jpg")) == []


def test_staff_photos_and_storage_off(member, sign_in, settings, tmp_path):
    settings.DOCUMENTS_STORAGE = "file"
    settings.DOCUMENTS_DIR = str(tmp_path)
    admin = sign_in(member("school_admin"))
    person = Staff.objects.create(staff_id="ST-10", first_name="Kojo", last_name="Asare")
    url = f"/api/v1/staff/{person.public_id}/photo/"
    assert admin.post(url, {"file": _png(300, 900)}, format="multipart").status_code == 200
    row = admin.get("/api/v1/staff/").json()["results"][0]
    assert row["photo"].startswith(url)
    settings.DOCUMENTS_STORAGE = ""
    assert admin.post(url, {"file": _png()}, format="multipart").json()["code"] == "storage_off"

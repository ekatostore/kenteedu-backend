"""Printable timetables: one class, one teacher, and every class (whole-school staff)."""

import pytest

from apps.people.models import Staff

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])

API = "/api/v1/timetable/pdf/"


def test_printing_timetables(school, classes, year, member, sign_in):
    admin = sign_in(member("school_admin"))
    jhs = classes["JHS 1A"]
    one = admin.get(API, {"class": str(jhs.public_id)})
    assert one.status_code == 200 and one["Content-Type"] == "application/pdf"
    assert one.content.startswith(b"%PDF") and "timetable-jhs-1a.pdf" in one["Content-Disposition"]
    staff = Staff.objects.create(staff_id="ST-1", first_name="Kojo", last_name="Asare")
    assert admin.get(API, {"teacher": str(staff.public_id)}).content.startswith(b"%PDF")
    assert admin.get(API, {"all": "classes"}).content.startswith(b"%PDF")
    assert admin.get(API).json()["code"] == "validation_error"

    teacher = sign_in(member("teacher"))
    assert teacher.get(API, {"all": "classes"}).status_code == 403

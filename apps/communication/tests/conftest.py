"""School API fixtures, plus a current year (2026/27, Term 1) with classes, and the people
the communication tests share."""

import pytest
from django.core.cache import cache

from apps.people.models import Enrollment, Guardian, Staff, Student, StudentGuardian
from apps.people.tests.conftest import *  # noqa: F403


@pytest.fixture
def people(classes, year, member, school):
    """JHS 1A with Efua (mother Ama has a portal account) and Yaw (father Kofi, SMS only);
    Mr Mensah is JHS 1A's class teacher; another parent has a child in Primary 5A."""
    jhs, p5 = classes["JHS 1A"], classes["Primary 5A"]
    teacher = member("teacher", name="Kojo Mensah", phone="+233244000001")
    Staff.objects.create(
        staff_id="ST-1",
        first_name="Kojo",
        last_name="Mensah",
        phone="+233244000001",
        account=teacher,
    )
    jhs.class_teacher = teacher
    jhs.save()
    mother = member("parent", name="Ama Boateng", phone="+233207113020", email=None)
    other_parent = member("parent", name="Esi Owusu", phone="+233207113099", email=None)

    def child(first, last, school_class, guardian_name, phone, account=None):
        student = Student.objects.create(
            admission_number=f"NB-{first}",
            first_name=first,
            last_name=last,
            gender="female",
            admission_date=year.starts_on,
        )
        Enrollment.objects.create(
            student=student, year=year, school_class=school_class, enrolled_on=year.starts_on
        )
        guardian = Guardian.objects.create(
            full_name=guardian_name,
            phone=phone,
            email=f"{first.lower()}.parent@example.test",
            account=account,
        )
        StudentGuardian.objects.create(student=student, guardian=guardian, is_primary=True)
        return student

    efua = child("Efua", "Boateng", jhs, "Ama Boateng", "+233207113020", mother)
    child("Yaw", "Darko", jhs, "Kofi Darko", "+233207113021")
    child("Akua", "Owusu", p5, "Esi Owusu", "+233207113099", other_parent)
    return {
        "teacher": teacher,
        "mother": mother,
        "other_parent": other_parent,
        "efua": efua,
        "jhs": jhs,
        "p5": p5,
    }


@pytest.fixture
def admin(member, sign_in):
    return sign_in(member("school_admin", name="Ama Owusu", phone="+233244999999"))


@pytest.fixture
def messaging_on(school):
    school.allowed_modules = [*school.allowed_modules, "messaging"]
    school.save(update_fields=["allowed_modules"])
    cache.clear()
    return school

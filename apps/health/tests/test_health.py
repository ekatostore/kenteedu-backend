"""Sick-bay visits and health alerts against the test school database."""

from datetime import date, timedelta

import pytest
from django.core.cache import cache
from django.utils import timezone

from apps.notifications.models import Notification
from apps.people.models import Enrollment, Guardian, Student, StudentGuardian, StudentHealth

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])

API = "/api/v1/health"
MOTHER = "+233244111222"
FATHER = "+233244333444"


@pytest.fixture
def on(school):
    school.allowed_modules = [*school.allowed_modules, "health"]
    school.save(update_fields=["allowed_modules"])
    cache.clear()
    return school


@pytest.fixture
def setup(on, classes, year, member):
    """JHS 1A (class teacher Mr Mensah): Efua (allergic to penicillin; her mother has the
    app) and Kofi (his father has no account). Primary 5A: Ama."""
    jhs, p5 = classes["JHS 1A"], classes["Primary 5A"]
    accounts = {
        "nurse": member("school_nurse", name="Comfort Addo"),
        "Mensah": member("teacher", name="Kojo Mensah"),
        "parent": member("parent", name="Akosua Boateng", phone=MOTHER, email=None),
    }
    jhs.class_teacher = accounts["Mensah"]
    jhs.save()
    students = {}
    for i, (first, school_class) in enumerate([("Efua", jhs), ("Kofi", jhs), ("Ama", p5)], start=1):
        student = Student.objects.create(
            admission_number=f"NB-2026-00{i}",
            first_name=first,
            last_name="Boateng",
            gender="female",
            date_of_birth=date(2014, 1, i),
            admission_date=year.starts_on,
        )
        Enrollment.objects.create(
            student=student, year=year, school_class=school_class, enrolled_on=year.starts_on
        )
        students[first] = student
    StudentHealth.objects.create(student=students["Efua"], allergies="Penicillin")
    StudentHealth.objects.create(student=students["Ama"], blood_group="O+")
    mother = Guardian.objects.create(
        full_name="Akosua Boateng", phone=MOTHER, account=accounts["parent"]
    )
    father = Guardian.objects.create(full_name="Kwesi Boateng", phone=FATHER)
    StudentGuardian.objects.create(student=students["Efua"], guardian=mother, is_primary=True)
    StudentGuardian.objects.create(student=students["Kofi"], guardian=father, is_primary=True)
    return {"accounts": accounts, "students": students}


def _visit(client, setup, name, **values):
    body = {
        "student": str(setup["students"][name].public_id),
        "complaint": "Headache and fever",
        "temperature": "38.4",
        "treatment": "Paracetamol, rest",
        **values,
    }
    return client.post(f"{API}/visits/", body, format="json")


def test_the_nurse_records_visits_and_families_hear_when_sent_home(setup, sign_in, sms_outbox):
    nurse = sign_in(setup["accounts"]["nurse"])
    rested = _visit(nurse, setup, "Efua", outcome="rested")
    assert rested.status_code == 201, rested.json()
    assert rested.json()["treatment"] == "Paracetamol, rest"
    assert rested.json()["shared_with_parents"] is False
    assert _visit(nurse, setup, "Efua", temperature="50").status_code == 400
    future = (timezone.now() + timedelta(hours=2)).isoformat()
    assert _visit(nurse, setup, "Efua", visited_at=future).status_code == 400

    # Kofi is sent home: his father has no account, so he gets an SMS.
    before = len(sms_outbox)
    home = _visit(nurse, setup, "Kofi", outcome="sent_home").json()
    assert home["shared_with_parents"] is True and home["parents_told_at"]
    texts = sms_outbox[before:]
    assert [t.recipients for t in texts] == [[FATHER]]
    assert "sent home" in texts[0].message

    # The class teacher sees both, without the treatment; teachers can't record.
    mensah = sign_in(setup["accounts"]["Mensah"])
    seen = mensah.get(f"{API}/visits/").json()
    assert seen["count"] == 2 and seen["can_record"] is False
    assert all(r["treatment"] is None for r in seen["results"])
    assert _visit(mensah, setup, "Efua").status_code == 403

    # The parent sees Efua's visit only once the nurse shares it.
    parent = sign_in(setup["accounts"]["parent"])
    assert parent.get(f"{API}/visits/").json()["count"] == 0
    shared = nurse.patch(
        f"{API}/visits/{rested.json()['id']}/", {"shared_with_parents": True}, format="json"
    ).json()
    assert shared["parents_told_at"]
    bell = Notification.objects.filter(recipient=setup["accounts"]["parent"].user).latest("pk")
    assert bell.title == "Sick bay visit · Efua"
    assert parent.get(f"{API}/visits/").json()["count"] == 1
    assert parent.get(f"{API}/alerts/").status_code == 403

    assert (
        mensah.patch(f"{API}/visits/{home['id']}/", {"notes": "x"}, format="json").status_code
        == 403
    )
    assert nurse.delete(f"{API}/visits/{home['id']}/").status_code == 204


def test_health_alerts(setup, sign_in):
    nurse = sign_in(setup["accounts"]["nurse"])
    every = nurse.get(f"{API}/alerts/").json()
    assert [r["student"]["full_name"] for r in every["results"]] == ["Efua Boateng"]
    assert every["results"][0]["allergies"] == "Penicillin"
    assert every["results"][0]["student"]["class_name"] == "JHS 1A"
    mensah = sign_in(setup["accounts"]["Mensah"])
    assert mensah.get(f"{API}/alerts/").json()["count"] == 1

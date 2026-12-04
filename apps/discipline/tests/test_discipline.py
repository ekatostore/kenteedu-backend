"""Discipline records against the test school database: recording, who sees and changes
what, serious actions, sharing with parents, and incident types."""

from datetime import date, timedelta

import pytest
from django.core.cache import cache
from django.utils import timezone

from apps.academics.models import ClassSubject, Subject
from apps.discipline.models import Incident
from apps.notifications.models import Notification
from apps.people.models import Enrollment, Guardian, Staff, Student, StudentGuardian

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])

API = "/api/v1/discipline"
MOTHER = "+233244111222"


@pytest.fixture
def on(school):
    school.allowed_modules = [*school.allowed_modules, "discipline"]
    school.save(update_fields=["allowed_modules"])
    cache.clear()
    return school


@pytest.fixture
def setup(on, classes, year, member):
    """JHS 1A: Efua and Kofi (class teacher Mr Mensah); Primary 5A: Ama. Ms Ofori teaches
    English in JHS 1A. Efua's mother has the parent app."""
    jhs, p5 = classes["JHS 1A"], classes["Primary 5A"]
    accounts = {
        "Mensah": member("teacher", name="Kojo Mensah"),
        "Ofori": member("teacher", name="Adwoa Ofori"),
        "admin": member("school_admin", name="Ama Owusu"),
        "parent": member("parent", name="Akosua Boateng", phone=MOTHER, email=None),
    }
    jhs.class_teacher = accounts["Mensah"]
    jhs.save()
    ofori = Staff.objects.create(
        staff_id="ST-2",
        first_name="Adwoa",
        last_name="Ofori",
        phone="+233244000002",
        account=accounts["Ofori"],
    )
    english = Subject.objects.create(code="ENG", name="English Language")
    ClassSubject.objects.create(school_class=jhs, subject=english, teacher=ofori)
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
    mother = Guardian.objects.create(
        full_name="Akosua Boateng", phone=MOTHER, account=accounts["parent"]
    )
    StudentGuardian.objects.create(student=students["Efua"], guardian=mother, is_primary=True)
    return {"accounts": accounts, "students": students}


def _type(client, name="Fighting"):
    types = client.get(f"{API}/options/").json()["types"]
    return next(t["id"] for t in types if t["name"] == name)


def _report(client, setup, *names, **values):
    body = {
        "students": [str(setup["students"][n].public_id) for n in names],
        "incident_type": _type(client, values.pop("type", "Fighting")),
        "occurred_on": timezone.localdate().isoformat(),
        "description": "Fought during break.",
        **values,
    }
    return client.post(f"{API}/", body, format="json")


def test_a_teacher_records_and_the_office_acts(setup, sign_in, sms_outbox):
    mensah = sign_in(setup["accounts"]["Mensah"])
    options = mensah.get(f"{API}/options/").json()
    assert options["manages"] is False and options["can_record"] is True
    assert {a["key"]: a["allowed"] for a in options["actions"]}["suspension"] is False
    assert "Bullying" in {t["name"] for t in options["types"]}

    made = _report(mensah, setup, "Efua", "Kofi", action="warning")
    assert made.status_code == 201, made.json()
    rows = made.json()["results"]
    assert [r["student"]["full_name"] for r in rows] == ["Efua Boateng", "Kofi Boateng"]
    assert rows[0]["student"]["class_name"] == "JHS 1A"
    assert Incident.objects.filter(batch__isnull=False).count() == 2
    assert _report(mensah, setup, "Efua", action="suspension").status_code == 403
    tomorrow = (timezone.localdate() + timedelta(days=1)).isoformat()
    assert _report(mensah, setup, "Efua", occurred_on=tomorrow).status_code == 400

    # A subject teacher sees only what they reported; the class teacher sees the class's.
    ofori = sign_in(setup["accounts"]["Ofori"])
    assert ofori.get(f"{API}/", {"term": "all"}).json()["count"] == 0
    _report(ofori, setup, "Kofi", type="Use of a mobile phone")
    assert ofori.get(f"{API}/", {"term": "all"}).json()["count"] == 1
    listed = mensah.get(f"{API}/", {"term": "all"}).json()
    assert listed["count"] == 3 and listed["summary"]["open"] == 3

    # The parent sees nothing until it's shared.
    parent = sign_in(setup["accounts"]["parent"])
    assert parent.get(f"{API}/").json()["count"] == 0

    admin = sign_in(setup["accounts"]["admin"])
    efua = rows[0]["id"]
    assert (
        mensah.patch(f"{API}/{efua}/", {"shared_with_parents": True}, format="json").status_code
        == 403
    )
    no_days = admin.patch(f"{API}/{efua}/", {"action": "suspension"}, format="json")
    assert no_days.status_code == 400
    today = timezone.localdate()
    before = len(sms_outbox)
    suspended = admin.patch(
        f"{API}/{efua}/",
        {
            "action": "suspension",
            "suspended_from": (today + timedelta(days=1)).isoformat(),
            "suspended_until": (today + timedelta(days=3)).isoformat(),
        },
        format="json",
    ).json()
    assert suspended["shared_with_parents"] is True and suspended["parents_told_at"]
    bell = Notification.objects.filter(recipient=setup["accounts"]["parent"].user).latest("pk")
    assert bell.title == "Behaviour record · Efua"
    assert "Action: Suspension." in bell.body
    assert [t.recipients for t in sms_outbox[before:]] == [[MOTHER]]

    seen = parent.get(f"{API}/").json()["results"]
    assert [r["id"] for r in seen] == [efua]
    assert seen[0]["reported_by"] is None and seen[0]["follow_up"] == ""
    # Telling the family happens once.
    admin.patch(f"{API}/{efua}/", {"action_notes": "Three days"}, format="json")
    assert Notification.objects.filter(recipient=setup["accounts"]["parent"].user).count() == 1

    resolved = admin.patch(f"{API}/{efua}/", {"status": "resolved"}, format="json").json()
    assert resolved["status"] == "resolved"
    # Once resolved, the reporter can't change it any more.
    kofi = rows[1]["id"]
    assert mensah.patch(f"{API}/{kofi}/", {"description": "x"}, format="json").status_code == 200
    assert mensah.patch(f"{API}/{efua}/", {"description": "x"}, format="json").status_code == 403
    assert mensah.delete(f"{API}/{kofi}/").status_code == 403
    assert admin.delete(f"{API}/{kofi}/").status_code == 204


def test_students_out_of_sight_and_the_module_switch(setup, school, sign_in):
    mensah = sign_in(setup["accounts"]["Mensah"])
    assert _report(mensah, setup, "Ama").status_code == 403  # not his class
    school.allowed_modules = [m for m in school.allowed_modules if m != "discipline"]
    school.save(update_fields=["allowed_modules"])
    cache.clear()
    off = sign_in(setup["accounts"]["Mensah"]).get(f"{API}/")
    assert off.status_code == 403 and off.json()["code"] == "module_off"


def test_incident_types(setup, sign_in):
    admin = sign_in(setup["accounts"]["admin"])
    mensah = sign_in(setup["accounts"]["Mensah"])
    added = admin.post(f"{API}/types/", {"name": "Littering", "severity": "minor"}, format="json")
    assert added.status_code == 201
    assert admin.post(f"{API}/types/", {"name": "littering"}, format="json").status_code == 409
    assert mensah.post(f"{API}/types/", {"name": "Spitting"}, format="json").status_code == 403
    littering = added.json()["id"]
    assert admin.delete(f"{API}/types/{littering}/").json() == {"outcome": "deleted"}
    _report(mensah, setup, "Efua", type="Lateness")
    lateness = _type(admin, "Lateness")
    assert admin.delete(f"{API}/types/{lateness}/").json() == {"outcome": "off"}
    assert "Lateness" not in {t["name"] for t in mensah.get(f"{API}/options/").json()["types"]}

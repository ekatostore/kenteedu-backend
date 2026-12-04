"""Multi-Campus against the test school database: Settings → Campuses, campus-limited
staff and the campus switcher, fee structures for one campus, and campus announcements."""

from datetime import date
from decimal import Decimal

import pytest
from django.core.cache import cache

from apps.campuses.models import Campus
from apps.fees.models import FeeStructure
from apps.fees.services import invoices
from apps.people.models import Enrollment, Guardian, Staff, Student, StudentGuardian

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])

API = "/api/v1/campuses"


@pytest.fixture
def setup(school, classes, year, member):
    """Multi-Campus on (with Fees). Efua in JHS 1A (moving to Kasoa), Kofi in Primary 5A
    (Main); each has a parent. The admin runs the school; Mr Asante keeps the fees."""
    school.allowed_modules = [*school.allowed_modules, "multi-campus"]
    school.save(update_fields=["allowed_modules"])
    cache.clear()
    accounts = {
        "admin": member("school_admin", name="Ama Owusu"),
        "kasoa": member("accountant", name="Kwame Asante"),
        "teacher": member("teacher", name="Kojo Asare"),
    }
    Staff.objects.create(
        staff_id="ST-10", first_name="Kojo", last_name="Asare", account=accounts["teacher"]
    )
    students = {}
    for i, (first, room) in enumerate([("Efua", "JHS 1A"), ("Kofi", "Primary 5A")], start=1):
        student = Student.objects.create(
            admission_number=f"NB-2026-00{i}",
            first_name=first,
            last_name="Boateng",
            gender="female",
            date_of_birth=date(2012, 1, i),
            admission_date=year.starts_on,
        )
        Enrollment.objects.create(
            student=student, year=year, school_class=classes[room], enrolled_on=year.starts_on
        )
        guardian = Guardian.objects.create(full_name=f"{first}'s mother", phone=f"+23324411122{i}")
        StudentGuardian.objects.create(student=student, guardian=guardian, is_primary=True)
        students[first] = student
    return {"accounts": accounts, "students": students}


def _campuses(admin, classes):
    main = admin.post(f"{API}/", {"name": "Main campus", "code": "main"}, format="json").json()
    assert main["code"] == "MAIN"
    kasoa = admin.post(f"{API}/", {"name": "Kasoa campus", "code": "KAS"}, format="json").json()
    moved = admin.put(
        f"{API}/{kasoa['id']}/classes/",
        {"classes": [str(classes["JHS 1A"].public_id)]},
        format="json",
    )
    assert moved.json() == {"moved": 1}
    return main, kasoa


def test_campuses_and_their_classes(setup, sign_in, classes):
    admin = sign_in(setup["accounts"]["admin"])
    _, kasoa = _campuses(admin, classes)
    # The first campus took every class; JHS 1A then moved to Kasoa.
    listed = {c["name"]: c for c in admin.get(f"{API}/").json()["results"]}
    assert listed["Main campus"]["classes"] == 2 and listed["Kasoa campus"]["classes"] == 1
    assert listed["Kasoa campus"]["students"] == 1
    assert admin.post(f"{API}/", {"name": "kasoa campus"}, format="json").status_code == 409
    assert admin.delete(f"{API}/{kasoa['id']}/").json()["code"] == "has_classes"
    rows = admin.get("/api/v1/academics/classes/").json()["results"]
    assert {r["name"]: r["campus"]["name"] for r in rows}["JHS 1A"] == "Kasoa campus"


def test_limited_staff_and_the_switcher(setup, sign_in, classes):
    admin = sign_in(setup["accounts"]["admin"])
    main, kasoa = _campuses(admin, classes)
    person = setup["accounts"]["kasoa"]
    changed = admin.put(
        f"{API}/access/{person.public_id}/", {"campuses": [kasoa["id"]]}, format="json"
    ).json()
    assert [c["name"] for c in changed["campuses"]] == ["Kasoa campus"]
    own = admin.put(
        f"{API}/access/{setup['accounts']['admin'].public_id}/",
        {"campuses": [main["id"]]},
        format="json",
    )
    assert own.json()["code"] == "own_access"

    limited = sign_in(person)
    names = [s["full_name"] for s in limited.get("/api/v1/students/").json()["results"]]
    assert names == ["Efua Boateng"]
    classes_seen = limited.get("/api/v1/academics/classes/").json()
    assert [c["name"] for c in classes_seen["results"]] == ["JHS 1A"]
    assert classes_seen["summary"]["classes"] == 1
    me = limited.get("/api/v1/me/").json()["campuses"]
    assert me["limited"] is True and [c["name"] for c in me["choices"]] == ["Kasoa campus"]
    assert limited.post(f"{API}/", {"name": "Annex"}, format="json").status_code == 403
    # Choosing a campus that isn't theirs changes nothing.
    limited.cookies["campus"] = main["id"]
    assert limited.get("/api/v1/students/").json()["count"] == 1

    # The admin sees everything, until the switcher picks a campus.
    assert admin.get("/api/v1/students/").json()["count"] == 2
    admin.cookies["campus"] = main["id"]
    names = [s["full_name"] for s in admin.get("/api/v1/students/").json()["results"]]
    assert names == ["Kofi Boateng"]
    assert admin.get("/api/v1/me/").json()["campuses"]["current"] == main["id"]
    admin.cookies["campus"] = ""
    assert admin.get("/api/v1/students/").json()["count"] == 2


def test_fee_structures_for_one_campus(setup, sign_in, classes, year):
    admin = sign_in(setup["accounts"]["admin"])
    main, kasoa = _campuses(admin, classes)
    term = year.terms.get(number=1)
    levels = [str(classes["JHS 1A"].level.public_id), str(classes["Primary 5A"].level.public_id)]

    def structure(name, campus, amount):
        return admin.post(
            "/api/v1/fees/structures/",
            {
                "name": name,
                "term": str(term.public_id),
                "levels": levels,
                "status": "active",
                "campus": campus,
                "items": [{"name": "Tuition", "amount": amount, "is_tuition": True}],
            },
            format="json",
        )

    made_main = structure("Main fees", main["id"], "1000.00")
    assert made_main.status_code == 201, made_main.json()
    assert made_main.json()["campus"]["name"] == "Main campus"
    assert structure("Kasoa fees", kasoa["id"], "800.00").status_code == 201
    clash = structure("Everyone", None, "900.00")
    assert clash.json()["code"] == "levels_taken"

    totals = {}
    for found in FeeStructure.objects.filter(term=term):
        for bill in invoices.plan(term, found):
            totals[bill.student.first_name] = sum(line.amount for line in bill.lines)
    assert totals == {"Kofi": Decimal("1000.00"), "Efua": Decimal("800.00")}

    # Kasoa's fees officer sees Kasoa's structure only, and can't make term invoices.
    admin.put(
        f"{API}/access/{setup['accounts']['kasoa'].public_id}/",
        {"campuses": [kasoa["id"]]},
        format="json",
    )
    limited = sign_in(setup["accounts"]["kasoa"])
    seen = limited.get("/api/v1/fees/structures/", {"term": str(term.public_id)}).json()
    assert [s["name"] for s in seen] == ["Kasoa fees"]
    assert limited.post("/api/v1/fees/invoices/generate/", {}, format="json").status_code == 403


def test_announcements_for_one_campus(setup, sign_in, classes):
    admin = sign_in(setup["accounts"]["admin"])
    _, kasoa = _campuses(admin, classes)
    body = {"audience": "parents", "title": "Sports day", "body": "Friday."}
    everyone = admin.post("/api/v1/announcements/estimate/", body, format="json").json()
    assert everyone["people"] == 2
    one = admin.post(
        "/api/v1/announcements/estimate/", {**body, "campus": kasoa["id"]}, format="json"
    ).json()
    assert one["people"] == 1
    options = admin.get("/api/v1/announcements/options/").json()
    assert {c["name"] for c in options["campuses"]} == {"Main campus", "Kasoa campus"}
    assert options["campus_required"] is False
    assert Campus.objects.count() == 2

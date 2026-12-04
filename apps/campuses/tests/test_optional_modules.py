"""G4: Multi-Campus limits in the optional modules' office views. The catalogue, routes,
hostels and stock stay the school's; the records about people follow the campuses in force
(a campus-limited office, or the switcher)."""

from datetime import timedelta

import pytest
from django.core.cache import cache
from django.utils import timezone

from apps.campuses.services import limit_people
from apps.discipline.models import Incident
from apps.discipline.services import ensure_types
from apps.discipline.services import types as incident_types
from apps.health.models import ClinicVisit
from apps.library.models import Book, Copy, Loan
from apps.people.models import Staff

from .conftest import ALIAS
from .test_campuses import _campuses, setup  # noqa: F401

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])


@pytest.fixture
def modules(school, setup):  # noqa: F811
    school.allowed_modules = [*school.allowed_modules, "discipline", "health", "library"]
    school.save(update_fields=["allowed_modules"])
    cache.clear()
    return setup


def _records(modules, year):
    admin_user = modules["accounts"]["admin"]
    ensure_types()
    kind = incident_types().first()
    term = year.terms.first()
    today = timezone.localdate()
    book = Book.objects.create(title="Things Fall Apart")
    for i, student in enumerate(modules["students"].values()):
        Incident.objects.create(
            student=student,
            term=term,
            incident_type=kind,
            occurred_on=today,
            description="Late for assembly",
            reported_by=admin_user,
        )
        ClinicVisit.objects.create(
            student=student, visited_at=timezone.now(), complaint="Headache", recorded_by=admin_user
        )
        copy = Copy.objects.create(book=book, accession_number=f"LIB-0000{i + 1}")
        Loan.objects.create(
            copy=copy, student=student, borrowed_on=today, due_on=today + timedelta(days=14)
        )


def test_the_office_sees_its_campus_in_the_optional_modules(modules, sign_in, classes, year):
    admin = sign_in(modules["accounts"]["admin"])
    _, kasoa = _campuses(admin, classes)  # Efua (JHS 1A) is at Kasoa, Kofi at Main
    _records(modules, year)

    def names(path, key="results"):
        rows = admin.get(path).json()[key]
        return sorted(r["student"]["full_name"] for r in rows if r.get("student"))

    assert names("/api/v1/discipline/") == ["Efua Boateng", "Kofi Boateng"]
    admin.cookies["campus"] = kasoa["id"]  # the switcher
    assert names("/api/v1/discipline/") == ["Efua Boateng"]
    assert names("/api/v1/health/visits/") == ["Efua Boateng"]
    assert len(admin.get("/api/v1/library/loans/").json()["results"]) == 1


def test_records_about_nobody_stay(modules, classes, sign_in, year):
    from apps.campuses import services as campuses

    admin_account = modules["accounts"]["admin"]
    admin = sign_in(admin_account)
    _, kasoa = _campuses(admin, classes)
    _records(modules, year)
    teacher = Staff.objects.get(staff_id="ST-10")  # works school-wide (no campus limit)
    book = Book.objects.get()
    Loan.objects.create(
        copy=Copy.objects.create(book=book, accession_number="LIB-00009"),
        staff=teacher,
        borrowed_on=timezone.localdate(),
        due_on=timezone.localdate(),
    )
    token = campuses.choose(kasoa["id"])
    try:
        loans = limit_people(admin_account, Loan.objects.all())
        assert sorted(
            (loan.student.first_name if loan.student else loan.staff.first_name) for loan in loans
        ) == ["Efua", "Kojo"]
    finally:
        campuses.reset(token)

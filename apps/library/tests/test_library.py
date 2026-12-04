"""The library against the test school database: the catalogue and numbered copies, the
desk (lend, return, renew, lost), limits, charges on the fees invoice, who sees which
loans, and overdue reminders."""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.core.cache import cache
from django.utils import timezone

from apps.fees.models import Invoice, InvoiceLine
from apps.library import services
from apps.library.models import Copy, Loan
from apps.notifications.models import Notification
from apps.people.models import Enrollment, Guardian, Staff, Student, StudentGuardian

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])

API = "/api/v1/library"
MOTHER = "+233244111222"


@pytest.fixture
def setup(school, classes, year, member):
    """The Library is on (with Fees). Efua (JHS 1A; her mother has the app) and Kofi;
    Mr Mensah teaches; Mrs Addo is the librarian."""
    cache.clear()
    accounts = {
        "librarian": member("librarian", name="Esi Addo"),
        "Mensah": member("teacher", name="Kojo Mensah"),
        "parent": member("parent", name="Akosua Boateng", phone=MOTHER, email=None),
    }
    mensah = Staff.objects.create(
        staff_id="ST-1",
        first_name="Kojo",
        last_name="Mensah",
        phone="+233244000001",
        account=accounts["Mensah"],
    )
    students = {}
    for i, first in enumerate(["Efua", "Kofi"], start=1):
        student = Student.objects.create(
            admission_number=f"NB-2026-00{i}",
            first_name=first,
            last_name="Boateng",
            gender="female",
            date_of_birth=date(2014, 1, i),
            admission_date=year.starts_on,
        )
        Enrollment.objects.create(
            student=student,
            year=year,
            school_class=classes["JHS 1A"],
            enrolled_on=year.starts_on,
        )
        students[first] = student
    mother = Guardian.objects.create(
        full_name="Akosua Boateng", phone=MOTHER, account=accounts["parent"]
    )
    StudentGuardian.objects.create(student=students["Efua"], guardian=mother, is_primary=True)
    return {"accounts": accounts, "students": students, "mensah": mensah}


def _book(client, **values):
    body = {"title": "Things Fall Apart", "authors": "Chinua Achebe", "copies": 3, **values}
    response = client.post(f"{API}/books/", body, format="json")
    assert response.status_code == 201, response.json()
    return response.json()


def test_the_catalogue_and_numbered_copies(setup, sign_in):
    librarian = sign_in(setup["accounts"]["librarian"])
    book = _book(librarian)
    assert [c["accession_number"] for c in book["copy_list"]] == [
        "LIB-00001",
        "LIB-00002",
        "LIB-00003",
    ]
    assert book["copies"] == 3 and book["available"] == 3
    labelled = librarian.post(
        f"{API}/books/{book['id']}/copies/", {"numbers": ["nb-l-100"]}, format="json"
    )
    assert labelled.json()["added"][0]["accession_number"] == "NB-L-100"
    twice = librarian.post(
        f"{API}/books/{book['id']}/copies/", {"numbers": ["NB-L-100"]}, format="json"
    )
    assert twice.status_code == 409
    more = librarian.post(f"{API}/books/{book['id']}/copies/", {"copies": 1}, format="json")
    assert more.json()["added"][0]["accession_number"] == "LIB-00004"

    teacher = sign_in(setup["accounts"]["Mensah"])
    found = teacher.get(f"{API}/books/", {"q": "achebe"}).json()["results"]
    assert [b["title"] for b in found] == ["Things Fall Apart"]
    assert teacher.get(f"{API}/books/", {"q": "LIB-00002"}).json()["count"] == 1
    assert teacher.post(f"{API}/books/", {"title": "X"}, format="json").status_code == 403
    assert "copy_list" not in teacher.get(f"{API}/books/{book['id']}/").json()


def test_lending_returning_limits_and_renewals(setup, sign_in):
    librarian = sign_in(setup["accounts"]["librarian"])
    _book(librarian)
    efua = str(setup["students"]["Efua"].public_id)

    found = librarian.get(f"{API}/borrowers/", {"q": "efua"}).json()["results"]
    assert found[0]["full_name"] == "Efua Boateng" and found[0]["limit"] == 2
    assert found[0]["detail"] == "NB-2026-001 · JHS 1A"

    lent = librarian.post(
        f"{API}/loans/", {"student": efua, "numbers": ["LIB-00001", "lib-00002"]}, format="json"
    )
    assert lent.status_code == 201, lent.json()
    loans = lent.json()["results"]
    today = timezone.localdate()
    assert loans[0]["due_on"] == (today + timedelta(days=14)).isoformat()
    assert Copy.objects.get(accession_number="LIB-00001").status == "on_loan"
    over = librarian.post(
        f"{API}/loans/", {"student": efua, "numbers": ["LIB-00003"]}, format="json"
    )
    assert over.json()["code"] == "over_limit"
    staff = librarian.post(
        f"{API}/loans/",
        {"staff": str(setup["mensah"].public_id), "numbers": ["LIB-00001"]},
        format="json",
    )
    assert staff.json()["code"] == "copy_unavailable"

    back = librarian.post(f"{API}/loans/return/", {"number": "LIB-00001"}, format="json").json()
    assert back["outcome"] == "returned"
    assert Copy.objects.get(accession_number="LIB-00001").status == "available"
    again = librarian.post(f"{API}/loans/return/", {"number": "LIB-00001"}, format="json")
    assert again.json()["code"] == "not_on_loan"

    # An overdue book blocks new loans until it's renewed or back.
    Loan.objects.filter(public_id=loans[1]["id"]).update(due_on=today - timedelta(days=2))
    blocked = librarian.post(
        f"{API}/loans/", {"student": efua, "numbers": ["LIB-00003"]}, format="json"
    )
    assert blocked.json()["code"] == "has_overdue"
    overdue = librarian.get(f"{API}/loans/", {"show": "overdue"}).json()["results"]
    assert overdue[0]["days_late"] == 2
    renewed = librarian.post(f"{API}/loans/{loans[1]['id']}/renew/").json()
    assert (
        renewed["due_on"] == (today + timedelta(days=14)).isoformat() and renewed["renewals"] == 1
    )
    assert (
        librarian.post(
            f"{API}/loans/", {"student": efua, "numbers": ["LIB-00003"]}, format="json"
        ).status_code
        == 201
    )

    # Staff borrow 5 for 30 days.
    staff = librarian.post(
        f"{API}/loans/",
        {"staff": str(setup["mensah"].public_id), "numbers": ["LIB-00001"]},
        format="json",
    ).json()["results"][0]
    assert staff["due_on"] == (today + timedelta(days=30)).isoformat()
    assert staff["borrower"]["detail"] == "Staff"


def test_lost_and_damaged_books_are_charged_on_the_fees_invoice(setup, sign_in, year):
    librarian = sign_in(setup["accounts"]["librarian"])
    _book(librarian)
    student = setup["students"]["Efua"]
    invoice = Invoice.objects.create(
        number="INV-2026-0001",
        student=student,
        term=year.terms.get(number=1),
        issued_on=year.starts_on,
        total=Decimal("1000.00"),
    )
    InvoiceLine.objects.create(
        invoice=invoice, description="Tuition", amount=Decimal("1000.00"), kind="item"
    )
    loans = librarian.post(
        f"{API}/loans/",
        {"student": str(student.public_id), "numbers": ["LIB-00001", "LIB-00002"]},
        format="json",
    ).json()["results"]

    lost = librarian.post(
        f"{API}/loans/{loans[0]['id']}/lost/",
        {"charge": "85.00", "note": "Left on a trotro"},
        format="json",
    ).json()
    assert lost["outcome"] == "lost" and lost["charged_on_invoice"] == "INV-2026-0001"
    invoice.refresh_from_db()
    assert invoice.total == Decimal("1085.00")
    assert Copy.objects.get(accession_number="LIB-00001").status == "lost"

    damaged = librarian.post(
        f"{API}/loans/{loans[1]['id']}/return/",
        {"damaged": True, "note": "Cover torn", "charge": "20"},
        format="json",
    ).json()
    assert damaged["outcome"] == "damaged"
    assert Copy.objects.get(accession_number="LIB-00002").condition == "Cover torn"
    invoice.refresh_from_db()
    assert invoice.total == Decimal("1105.00")


def test_who_sees_which_loans_and_overdue_reminders(setup, school, sign_in):
    librarian = sign_in(setup["accounts"]["librarian"])
    _book(librarian)
    efua, kofi = setup["students"]["Efua"], setup["students"]["Kofi"]
    for student, number in ((efua, "LIB-00001"), (kofi, "LIB-00002")):
        librarian.post(
            f"{API}/loans/",
            {"student": str(student.public_id), "numbers": [number]},
            format="json",
        )
    librarian.post(
        f"{API}/loans/",
        {"staff": str(setup["mensah"].public_id), "numbers": ["LIB-00003"]},
        format="json",
    )
    parent = sign_in(setup["accounts"]["parent"])
    mine = parent.get(f"{API}/loans/").json()["results"]
    assert [loan["borrower"]["full_name"] for loan in mine] == ["Efua Boateng"]
    teacher = sign_in(setup["accounts"]["Mensah"])
    assert [
        loan["copy"]["accession_number"] for loan in teacher.get(f"{API}/loans/").json()["results"]
    ] == ["LIB-00003"]
    assert len(librarian.get(f"{API}/loans/").json()["results"]) == 3

    today = timezone.localdate()
    Loan.objects.update(due_on=today - timedelta(days=1))
    assert services.remind_overdue(school, today=today) == 3
    bell = Notification.objects.filter(recipient=setup["accounts"]["parent"].user).latest("pk")
    assert bell.title == "Efua’s library book is overdue · Things Fall Apart"
    assert services.remind_overdue(school, today=today + timedelta(days=1)) == 0  # weekly
    assert services.remind_overdue(school, today=today + timedelta(days=7)) == 3


def test_settings_and_the_module_switch(setup, school, sign_in):
    librarian = sign_in(setup["accounts"]["librarian"])
    body = {
        "student_limit": 3,
        "student_days": 7,
        "staff_limit": 5,
        "staff_days": 30,
        "reminders": True,
        "prefix": "NB-",
    }
    saved = librarian.put(f"{API}/settings/", body, format="json").json()
    assert saved["next_number"] == "NB-00001"
    teacher = sign_in(setup["accounts"]["Mensah"])
    assert teacher.put(f"{API}/settings/", body, format="json").status_code == 403
    school.allowed_modules = [m for m in school.allowed_modules if m != "library"]
    school.save(update_fields=["allowed_modules"])
    cache.clear()
    off = sign_in(setup["accounts"]["librarian"]).get(f"{API}/books/")
    assert off.status_code == 403

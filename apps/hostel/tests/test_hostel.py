"""Hostel against the test school database: hostels and rooms, beds and moves, exeats and
what families hear, the nightly roll call, and the boarding fee by hostel."""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.core.cache import cache
from django.utils import timezone

from apps.fees.models import FeeStructure
from apps.fees.services import invoices
from apps.hostel import services
from apps.hostel.models import Boarder, Exeat
from apps.notifications.models import Notification
from apps.people.models import Enrollment, Guardian, Staff, Student, StudentGuardian

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])

API = "/api/v1/hostel"
MOTHER = "+233244111222"
FATHER = "+233244333444"


@pytest.fixture
def setup(school, classes, year, member):
    """Hostel on (with Fees). Efua and Ama (girls; Efua's mother has the app) and Kofi (a
    boy; his father hasn't) in JHS 1A. Mrs Mensah, a teacher, is housemistress of the girls'
    hostel; Mr Asare teaches but runs no hostel; the admin runs the hostels."""
    school.allowed_modules = [*school.allowed_modules, "hostel"]
    school.save(update_fields=["allowed_modules"])
    cache.clear()
    accounts = {
        "admin": member("school_admin", name="Ama Owusu"),
        "mistress": member("teacher", name="Grace Mensah", phone="+233244555666"),
        "teacher": member("teacher", name="Kojo Asare"),
        "parent": member("parent", name="Akosua Boateng", phone=MOTHER, email=None),
        "accountant": member("accountant", name="Kwame Asante"),
    }
    mistress = Staff.objects.create(
        staff_id="ST-9",
        first_name="Grace",
        last_name="Mensah",
        phone="+233244555666",
        account=accounts["mistress"],
    )
    Staff.objects.create(
        staff_id="ST-10", first_name="Kojo", last_name="Asare", account=accounts["teacher"]
    )
    students = {}
    for i, (first, gender) in enumerate(
        [("Efua", "female"), ("Ama", "female"), ("Kofi", "male")], start=1
    ):
        student = Student.objects.create(
            admission_number=f"NB-2026-00{i}",
            first_name=first,
            last_name="Boateng",
            gender=gender,
            date_of_birth=date(2012, 1, i),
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
    father = Guardian.objects.create(full_name="Kwesi Boateng", phone=FATHER)
    StudentGuardian.objects.create(student=students["Efua"], guardian=mother, is_primary=True)
    StudentGuardian.objects.create(student=students["Ama"], guardian=father, is_primary=True)
    return {"accounts": accounts, "students": students, "mistress": mistress}


def _hostel(admin, setup, **values):
    body = {
        "name": "Yaa Asantewaa House",
        "gender": "female",
        "master": str(setup["mistress"].public_id),
        "fee": "1200.00",
        "rooms": [{"name": "Room 1", "beds": 1}, {"name": "Room 2", "beds": 4}],
        **values,
    }
    response = admin.post(f"{API}/hostels/", body, format="json")
    assert response.status_code == 201, response.json()
    return response.json()


def _bed(admin, setup, hostel, name, room=0, **values):
    body = {
        "student": str(setup["students"][name].public_id),
        "hostel": hostel["id"],
        "room": hostel["rooms"][room]["id"],
        **values,
    }
    return admin.post(f"{API}/boarders/", body, format="json")


def test_hostels_rooms_beds_and_moves(setup, sign_in):
    admin = sign_in(setup["accounts"]["admin"])
    girls = _hostel(admin, setup)
    assert [r["name"] for r in girls["rooms"]] == ["Room 1", "Room 2"] and girls["beds"] == 5
    assert _bed(admin, setup, girls, "Kofi").json()["code"] == "wrong_hostel"
    assert _bed(admin, setup, girls, "Efua", bed="1").status_code == 201
    assert _bed(admin, setup, girls, "Efua").json()["code"] == "already_boarding"
    assert _bed(admin, setup, girls, "Ama").json()["code"] == "room_full"
    assert _bed(admin, setup, girls, "Ama", bed="1", over_capacity=True).json()["code"] == (
        "bed_taken"
    )
    assert _bed(admin, setup, girls, "Ama", room=1, bed="2").status_code == 201

    # A hostel with a girl in it can't become a boys' hostel, nor be deleted.
    changed = admin.patch(f"{API}/hostels/{girls['id']}/", {"gender": "male"}, format="json")
    assert changed.json()["code"] == "has_boarders"
    assert admin.delete(f"{API}/hostels/{girls['id']}/").json()["code"] == "has_boarders"

    # Moving to another hostel ends the old stay (last night) and starts a new one.
    mixed = _hostel(admin, setup, name="Annex", gender="mixed", master=None, fee=None)
    ama = Boarder.objects.get(student=setup["students"]["Ama"])
    Boarder.objects.filter(pk=ama.pk).update(starts_on=timezone.localdate() - timedelta(days=10))
    moved = admin.patch(f"{API}/boarders/{ama.public_id}/", {"hostel": mixed["id"]}, format="json")
    assert moved.json()["hostel"]["name"] == "Annex" and moved.json()["room"] is None
    assert Boarder.objects.filter(student=setup["students"]["Ama"]).count() == 2

    # A room that's removed leaves its boarders in the hostel without a room.
    keep = girls["rooms"][1]
    admin.patch(f"{API}/hostels/{girls['id']}/", {"rooms": [keep]}, format="json")
    detail = admin.get(f"{API}/hostels/{girls['id']}/").json()
    assert [r["name"] for r in detail["rooms"]] == ["Room 2"]
    assert [b["room"] for b in detail["boarder_list"]] == [None]

    # The housemistress sees her hostel only; another teacher sees none; the parent sees
    # her child's boarding.
    mistress = sign_in(setup["accounts"]["mistress"])
    hostels = mistress.get(f"{API}/").json()["hostels"]
    assert [h["name"] for h in hostels] == ["Yaa Asantewaa House"] and hostels[0]["on_staff"]
    assert mistress.post(f"{API}/hostels/", {"name": "X"}, format="json").status_code == 403
    teacher = sign_in(setup["accounts"]["teacher"])
    assert teacher.get(f"{API}/").json()["hostels"] == []
    parent = sign_in(setup["accounts"]["parent"])
    mine = parent.get(f"{API}/mine/").json()["results"]
    assert [m["student"]["full_name"] for m in mine] == ["Efua Boateng"]
    assert mine[0]["hostel_detail"]["master"]["full_name"] == "Grace Mensah"


def test_exeats_and_what_families_hear(setup, sign_in, school, sms_outbox):
    admin = sign_in(setup["accounts"]["admin"])
    girls = _hostel(admin, setup)
    _bed(admin, setup, girls, "Efua")
    _bed(admin, setup, girls, "Ama", room=1)
    mistress = sign_in(setup["accounts"]["mistress"])
    now = timezone.now()
    body = {
        "student": str(setup["students"]["Efua"].public_id),
        "kind": "weekend",
        "collected_by": "Mother, Akosua Boateng",
        "leaves_at": (now + timedelta(hours=1)).isoformat(),
        "due_back_at": (now + timedelta(days=2)).isoformat(),
    }
    teacher = sign_in(setup["accounts"]["teacher"])
    assert teacher.post(f"{API}/exeats/", body, format="json").status_code == 403
    granted = mistress.post(f"{API}/exeats/", body, format="json")
    assert granted.status_code == 201, granted.json()
    exeat = granted.json()
    assert exeat["status"] == "granted"
    assert mistress.post(f"{API}/exeats/", body, format="json").json()["code"] == "has_exeat"
    bell = Notification.objects.filter(recipient=setup["accounts"]["parent"].user).latest("pk")
    assert bell.title == "Exeat for Efua" and "Collected by Mother" in bell.body

    before = len(sms_outbox)
    left = mistress.post(f"{API}/exeats/{exeat['id']}/left/").json()
    assert left["status"] == "out"
    assert [t.recipients for t in sms_outbox[before:]] == [[MOTHER]]
    assert mistress.post(f"{API}/exeats/{exeat['id']}/cancel/").status_code == 409

    # Not back on time: the family, the housemistress and the office are told, once.
    Exeat.objects.filter(public_id=exeat["id"]).update(due_back_at=now - timedelta(minutes=5))
    assert services.flag_late(school) == 1
    assert services.flag_late(school) == 0
    late = Notification.objects.filter(recipient=setup["accounts"]["mistress"].user).latest("pk")
    assert late.title == "Late from exeat · Efua Boateng"
    assert Notification.objects.filter(
        recipient=setup["accounts"]["admin"].user, title__startswith="Late from exeat"
    ).exists()
    assert mistress.get(f"{API}/exeats/", {"show": "late"}).json()["count"] == 1

    back = mistress.post(f"{API}/exeats/{exeat['id']}/back/").json()
    assert back["status"] == "back" and back["late"] is False
    parent = sign_in(setup["accounts"]["parent"])
    titles = list(
        Notification.objects.filter(recipient=setup["accounts"]["parent"].user)
        .order_by("pk")
        .values_list("title", flat=True)
    )
    assert titles == [
        "Exeat for Efua",
        "Efua has left school on exeat",
        "Efua hasn’t returned from exeat",
        "Efua is back at school",
    ]
    mine = parent.get(f"{API}/mine/").json()["results"][0]["exeats"]
    assert [e["status"] for e in mine] == ["back"]


def test_the_nightly_roll_call(setup, sign_in, school):
    admin = sign_in(setup["accounts"]["admin"])
    girls = _hostel(admin, setup)
    _bed(admin, setup, girls, "Efua")
    _bed(admin, setup, girls, "Ama", room=1)
    efua, ama = setup["students"]["Efua"], setup["students"]["Ama"]
    # Efua left on exeat this morning.
    Exeat.objects.create(
        student=efua,
        hostel_id=Boarder.objects.get(student=efua).hostel_id,
        leaves_at=timezone.now() - timedelta(hours=2),
        due_back_at=timezone.now() + timedelta(days=2),
        left_at=timezone.now() - timedelta(hours=2),
    )
    mistress = sign_in(setup["accounts"]["mistress"])
    url = f"{API}/hostels/{girls['id']}/roll-call/"
    sheet = mistress.get(url).json()
    assert [(b["student"]["full_name"], b["on_exeat"]) for b in sheet["boarders"]] == [
        ("Efua Boateng", True),
        ("Ama Boateng", False),
    ]
    teacher = sign_in(setup["accounts"]["teacher"])
    assert teacher.get(url).status_code == 404  # not a hostel they can see

    half = mistress.put(
        url,
        {"marks": [{"student": str(efua.public_id), "status": "exeat"}], "submit": True},
        format="json",
    )
    assert half.json()["code"] == "incomplete"
    marks = [
        {"student": str(efua.public_id), "status": "exeat"},
        {"student": str(ama.public_id), "status": "absent"},
    ]
    done = mistress.put(url, {"marks": marks, "submit": True}, format="json").json()
    assert done["submitted_at"]
    assert [b["status"] for b in done["boarders"]] == ["exeat", "absent"]
    alert = Notification.objects.filter(recipient=setup["accounts"]["admin"].user).latest("pk")
    assert alert.title == "1 absent at roll call · Yaa Asantewaa House"
    assert "Ama Boateng" in alert.body
    mistress.put(url, {"marks": marks, "submit": True}, format="json")
    assert (
        Notification.objects.filter(
            recipient=setup["accounts"]["admin"].user, title__contains="roll call"
        ).count()
        == 1
    )
    tomorrow = (timezone.localdate() + timedelta(days=1)).isoformat()
    assert mistress.get(url, {"date": tomorrow}).status_code == 400


def test_boarders_pay_their_hostels_fee(setup, sign_in, year, classes):
    admin = sign_in(setup["accounts"]["admin"])
    girls = _hostel(admin, setup)
    annex = _hostel(admin, setup, name="Annex", gender="mixed", master=None, fee=None)
    _bed(admin, setup, girls, "Efua")
    _bed(admin, setup, annex, "Kofi")
    accountant = sign_in(setup["accounts"]["accountant"])
    term = year.terms.get(number=1)
    made = accountant.post(
        "/api/v1/fees/structures/",
        {
            "name": "JHS fees",
            "term": str(term.public_id),
            "levels": [str(classes["JHS 1A"].level.public_id)],
            "due_on": term.ends_on.isoformat(),
            "status": "active",
            "items": [
                {"name": "Tuition", "amount": "1000.00", "is_tuition": True},
                {"name": "Boarding", "amount": "900.00", "who_pays": "boarders"},
            ],
        },
        format="json",
    )
    assert made.status_code == 201, made.json()
    assert made.json()["items"][1]["required"] is False
    structure = FeeStructure.objects.get(public_id=made.json()["id"])
    bills = {b.student.first_name: b for b in invoices.plan(term, structure, hostel=True)}
    totals = {name: sum(line.amount for line in bill.lines) for name, bill in bills.items()}
    assert totals == {
        "Efua": Decimal("2200.00"),  # her hostel's fee
        "Kofi": Decimal("1900.00"),  # the Annex has no fee: the structure's amount
        "Ama": Decimal("1000.00"),  # a day student
    }
    off = {b.student.first_name: b for b in invoices.plan(term, structure, hostel=False)}
    assert sum(line.amount for line in off["Efua"].lines) == Decimal("1000.00")

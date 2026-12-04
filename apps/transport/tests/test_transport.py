"""Transport against the test school database: routes and stops, riders and seats, moving
riders, the boarding register and what families are told, and the bus fee by route."""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.core.cache import cache
from django.utils import timezone

from apps.fees.models import FeeStructure
from apps.fees.services import invoices
from apps.notifications.models import Notification
from apps.people.models import Enrollment, Guardian, Staff, Student, StudentGuardian
from apps.transport.models import Rider

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])

API = "/api/v1/transport"
MOTHER = "+233244111222"
FATHER = "+233244333444"


@pytest.fixture
def setup(school, classes, year, member):
    """Transport on (with Fees). Efua (her mother has the app) and Kofi (his father hasn't)
    in JHS 1A; Mr Tetteh drives (with a sign-in), the admin runs transport."""
    school.allowed_modules = [*school.allowed_modules, "transport"]
    school.save(update_fields=["allowed_modules"])
    cache.clear()
    accounts = {
        "admin": member("school_admin", name="Ama Owusu"),
        "driver": member("driver", name="Kwaku Tetteh", phone="+233244555666"),
        "parent": member("parent", name="Akosua Boateng", phone=MOTHER, email=None),
        "accountant": member("accountant", name="Kwame Asante"),
    }
    driver = Staff.objects.create(
        staff_id="ST-9",
        first_name="Kwaku",
        last_name="Tetteh",
        phone="+233244555666",
        account=accounts["driver"],
    )
    students = {}
    for i, first in enumerate(["Efua", "Kofi", "Yaw"], start=1):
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
    father = Guardian.objects.create(full_name="Kwesi Boateng", phone=FATHER)
    StudentGuardian.objects.create(student=students["Efua"], guardian=mother, is_primary=True)
    StudentGuardian.objects.create(student=students["Kofi"], guardian=father, is_primary=True)
    return {"accounts": accounts, "students": students, "driver": driver}


def _route(admin, setup, **values):
    vehicle = admin.post(
        f"{API}/vehicles/",
        {"name": "Bus 1", "registration": "GR 1234-21", "capacity": 2},
        format="json",
    ).json()
    body = {
        "name": "Route A · Kasoa",
        "vehicle": vehicle["id"],
        "driver": str(setup["driver"].public_id),
        "fare": "450.00",
        "one_way_fare": "250.00",
        "stops": [
            {"name": "Kasoa Junction", "pickup_at": "06:30", "dropoff_at": "15:40"},
            {"name": "Old Barrier", "pickup_at": "06:45", "dropoff_at": "15:25"},
        ],
        **values,
    }
    response = admin.post(f"{API}/routes/", body, format="json")
    assert response.status_code == 201, response.json()
    return response.json()


def _ride(admin, setup, route, name, **values):
    body = {
        "student": str(setup["students"][name].public_id),
        "route": route["id"],
        "stop": route["stops"][0]["id"],
        **values,
    }
    return admin.post(f"{API}/riders/", body, format="json")


def test_routes_riders_and_seats(setup, sign_in):
    admin = sign_in(setup["accounts"]["admin"])
    route = _route(admin, setup)
    assert [s["name"] for s in route["stops"]] == ["Kasoa Junction", "Old Barrier"]
    assert _ride(admin, setup, route, "Efua").status_code == 201
    assert _ride(admin, setup, route, "Efua").json()["code"] == "already_riding"
    assert _ride(admin, setup, route, "Kofi", direction="morning").status_code == 201
    full = _ride(admin, setup, route, "Yaw")
    assert full.json()["code"] == "route_full"
    assert _ride(admin, setup, route, "Yaw", over_capacity=True).status_code == 201

    # A stop that's removed leaves its riders on the route without a stop.
    keep = route["stops"][1]
    admin.patch(f"{API}/routes/{route['id']}/", {"stops": [keep]}, format="json")
    detail = admin.get(f"{API}/routes/{route['id']}/").json()
    assert [s["name"] for s in detail["stops"]] == ["Old Barrier"]
    assert {r["stop"] for r in detail["rider_list"]} == {None}
    assert admin.delete(f"{API}/routes/{route['id']}/").json()["code"] == "has_riders"

    # Moving to another route ends the old ride (from yesterday) and starts a new one.
    other = admin.post(f"{API}/routes/", {"name": "Route B · Madina"}, format="json").json()
    efua = Rider.objects.get(student=setup["students"]["Efua"])
    Rider.objects.filter(pk=efua.pk).update(starts_on=timezone.localdate() - timedelta(days=10))
    moved = admin.patch(f"{API}/riders/{efua.public_id}/", {"route": other["id"]}, format="json")
    assert moved.json()["route"]["name"] == "Route B · Madina"
    assert Rider.objects.filter(student=setup["students"]["Efua"]).count() == 2

    # The driver sees his route; parents see their child's ride.
    driver = sign_in(setup["accounts"]["driver"])
    routes = driver.get(f"{API}/").json()["routes"]
    assert [r["name"] for r in routes] == ["Route A · Kasoa"] and routes[0]["crew"] is True
    assert driver.post(f"{API}/routes/", {"name": "X"}, format="json").status_code == 403
    parent = sign_in(setup["accounts"]["parent"])
    mine = parent.get(f"{API}/mine/").json()["results"]
    assert [r["student"]["full_name"] for r in mine] == ["Efua Boateng"]
    assert mine[0]["route"]["name"] == "Route B · Madina"


def test_the_boarding_register_and_what_families_hear(setup, sign_in, sms_outbox):
    admin = sign_in(setup["accounts"]["admin"])
    route = _route(admin, setup)
    _ride(admin, setup, route, "Efua")
    _ride(admin, setup, route, "Kofi", direction="morning")
    driver = sign_in(setup["accounts"]["driver"])
    morning = driver.get(f"{API}/routes/{route['id']}/register/", {"trip": "morning"}).json()
    assert [r["student"]["full_name"] for r in morning["riders"]] == [
        "Efua Boateng",
        "Kofi Boateng",
    ]
    afternoon = driver.get(f"{API}/routes/{route['id']}/register/", {"trip": "afternoon"}).json()
    assert [r["student"]["full_name"] for r in afternoon["riders"]] == ["Efua Boateng"]

    efua, kofi = (str(setup["students"][n].public_id) for n in ("Efua", "Kofi"))
    half = driver.put(
        f"{API}/routes/{route['id']}/register/",
        {"trip": "morning", "marks": [{"student": efua, "boarded": True}], "submit": True},
        format="json",
    )
    assert half.json()["code"] == "incomplete"
    done = driver.put(
        f"{API}/routes/{route['id']}/register/",
        {
            "trip": "morning",
            "marks": [{"student": efua, "boarded": True}, {"student": kofi, "boarded": False}],
            "submit": True,
        },
        format="json",
    ).json()
    assert done["submitted_at"]
    bell = Notification.objects.filter(recipient=setup["accounts"]["parent"].user).latest("pk")
    assert bell.title == "Efua boarded the bus to school"
    assert "Kasoa Junction" in bell.body

    # Efua misses the bus home: her mother is told (SMS offered), once.
    before = len(sms_outbox)
    driver.put(
        f"{API}/routes/{route['id']}/register/",
        {"trip": "afternoon", "marks": [{"student": efua, "boarded": False}], "submit": True},
        format="json",
    )
    last = Notification.objects.filter(recipient=setup["accounts"]["parent"].user).latest("pk")
    assert last.title == "Efua didn’t board the bus home"
    assert [t.recipients for t in sms_outbox[before:]] == [[MOTHER]]
    driver.put(
        f"{API}/routes/{route['id']}/register/",
        {"trip": "afternoon", "marks": [{"student": efua, "boarded": False}], "submit": True},
        format="json",
    )
    assert Notification.objects.filter(recipient=setup["accounts"]["parent"].user).count() == 2

    parent = sign_in(setup["accounts"]["parent"])
    today = parent.get(f"{API}/mine/").json()["results"][0]["today"]
    assert today == {"morning": True, "afternoon": False}
    tomorrow = (timezone.localdate() + timedelta(days=1)).isoformat()
    future = driver.get(
        f"{API}/routes/{route['id']}/register/", {"trip": "morning", "date": tomorrow}
    )
    assert future.status_code == 400


def test_riders_pay_their_routes_fare(setup, sign_in, year, classes, school):
    admin = sign_in(setup["accounts"]["admin"])
    route = _route(admin, setup)
    _ride(admin, setup, route, "Efua")
    _ride(admin, setup, route, "Kofi", direction="morning")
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
                {"name": "School bus", "amount": "300.00", "who_pays": "transport"},
            ],
        },
        format="json",
    )
    assert made.status_code == 201, made.json()
    structure = FeeStructure.objects.get(public_id=made.json()["id"])
    bills = {b.student.first_name: b for b in invoices.plan(term, structure, transport=True)}
    totals = {name: sum(line.amount for line in bill.lines) for name, bill in bills.items()}
    assert totals == {
        "Efua": Decimal("1450.00"),  # both ways: the route's fare
        "Kofi": Decimal("1250.00"),  # mornings only: the one-way fare
        "Yaw": Decimal("1000.00"),  # doesn't ride
    }
    off = {b.student.first_name: b for b in invoices.plan(term, structure, transport=False)}
    assert sum(line.amount for line in off["Efua"].lines) == Decimal("1000.00")

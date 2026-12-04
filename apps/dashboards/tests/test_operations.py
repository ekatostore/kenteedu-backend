"""Dashboard tiles for the optional modules: the office's figures and a parent's child."""

import zoneinfo
from datetime import date, datetime, timedelta

import pytest
from django.core.cache import cache

from apps.dashboards import services
from apps.hostel.models import Boarder, Exeat, Hostel
from apps.inventory.models import Item
from apps.people.models import Enrollment, Guardian, Student, StudentGuardian
from apps.tenancy.middleware import resolve

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])

NOW = datetime(2026, 11, 23, 9, 35, tzinfo=zoneinfo.ZoneInfo("Africa/Accra"))


@pytest.fixture
def world(school, classes, year, member):
    school.allowed_modules = [*school.allowed_modules, "hostel", "inventory"]
    school.save(update_fields=["allowed_modules"])
    cache.clear()
    efua = Student.objects.create(
        admission_number="NB-2026-001",
        first_name="Efua",
        last_name="Boateng",
        gender="female",
        date_of_birth=date(2012, 1, 1),
        admission_date=year.starts_on,
    )
    Enrollment.objects.create(
        student=efua, year=year, school_class=classes["JHS 1A"], enrolled_on=year.starts_on
    )
    parent = member("parent", name="Akosua Boateng", email=None, phone="+233244111222")
    mother = Guardian.objects.create(
        full_name="Akosua Boateng", phone="+233244111222", account=parent
    )
    StudentGuardian.objects.create(student=efua, guardian=mother, is_primary=True)
    hostel = Hostel.objects.create(name="Yaa Asantewaa House", gender="female")
    Boarder.objects.create(student=efua, hostel=hostel, starts_on=year.starts_on)
    # Efua went home for the weekend and is a day late back.
    Exeat.objects.create(
        student=efua,
        hostel=hostel,
        leaves_at=NOW - timedelta(days=3),
        due_back_at=NOW - timedelta(hours=16),
        left_at=NOW - timedelta(days=3),
    )
    Item.objects.create(name="Chalk (box)", unit="boxes", reorder_level=5, quantity=2)
    return {"admin": member("school_admin", name="Ama Owusu"), "parent": parent, "efua": efua}


def test_the_office_tiles(world, school):
    data = services.for_account(world["admin"], resolve(school.slug), now=NOW)
    tiles = {t["key"]: t for t in data["widgets"]["operations"]}
    assert tiles["inventory"]["value"] == 1 and tiles["inventory"]["tone"] == "attention"
    assert tiles["hostel"]["value"] == 1 and tiles["hostel"]["tone"] == "alert"
    assert tiles["hostel"]["detail"] == "1 late back"
    assert tiles["library"]["label"] == "Overdue books"


def test_a_parents_child_tiles(world, school):
    data = services.for_account(world["parent"], resolve(school.slug), now=NOW)
    [boarding] = data["widgets"]["operations"]
    assert boarding["key"] == "hostel" and boarding["value"] == "Late back"
    assert boarding["tone"] == "alert"

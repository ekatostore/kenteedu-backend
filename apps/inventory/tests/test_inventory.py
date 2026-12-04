"""Inventory against the test school database: stock and its movements, low-stock alerts,
student items charged on the fees invoice, staff requests to the store, and the asset
register."""

from datetime import date
from decimal import Decimal

import pytest
from django.core.cache import cache

from apps.fees.models import Invoice, InvoiceLine
from apps.inventory.models import Item
from apps.notifications.models import Notification
from apps.people.models import Enrollment, Staff, Student

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])

API = "/api/v1/inventory"


@pytest.fixture
def setup(school, classes, year, member):
    """Inventory on (with Fees). Mrs Sarpong keeps the store; Mr Asare teaches (a staff
    record with a sign-in); Efua is in JHS 1A."""
    school.allowed_modules = [*school.allowed_modules, "inventory"]
    school.save(update_fields=["allowed_modules"])
    cache.clear()
    accounts = {
        "store": member("storekeeper", name="Abena Sarpong"),
        "teacher": member("teacher", name="Kojo Asare"),
        "parent": member("parent", name="Akosua Boateng", email=None, phone="+233244111222"),
    }
    teacher = Staff.objects.create(
        staff_id="ST-10", first_name="Kojo", last_name="Asare", account=accounts["teacher"]
    )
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
    return {"accounts": accounts, "teacher": teacher, "efua": efua}


def _item(store, **values):
    body = {
        "name": "Exercise book (A4)",
        "category": "Stationery",
        "unit": "pieces",
        "reorder_level": 20,
        "price": "6.50",
        "opening": 100,
        **values,
    }
    response = store.post(f"{API}/items/", body, format="json")
    assert response.status_code == 201, response.json()
    return response.json()


def test_stock_movements_and_low_stock(setup, sign_in):
    store = sign_in(setup["accounts"]["store"])
    item = _item(store)
    assert item["quantity"] == 100 and item["low"] is False
    url = f"{API}/items/{item['id']}"
    got = store.post(
        f"{url}/received/",
        {"quantity": 50, "supplier": "Kingdom Books", "unit_cost": "4.80", "reference": "DN-77"},
        format="json",
    ).json()
    assert got["balance"] == 150
    assert (
        store.post(f"{url}/issued/", {"quantity": 5}, format="json").json()["code"]
        == "validation_error"
    )
    teacher = str(setup["teacher"].public_id)
    out = store.post(f"{url}/issued/", {"quantity": 500, "staff": teacher}, format="json")
    assert out.json()["code"] == "not_enough"

    # Down to the reorder level: the storekeeper is told once, until it's back above.
    store.post(f"{url}/issued/", {"quantity": 130, "staff": teacher}, format="json")
    low = Notification.objects.filter(recipient=setup["accounts"]["store"].user)
    assert [n.title for n in low] == ["Low stock · Exercise book (A4)"]
    store.post(f"{url}/written_off/", {"quantity": 2, "note": "Water damage"}, format="json")
    assert low.count() == 1
    counted = store.post(f"{url}/adjusted/", {"counted": 15}, format="json").json()
    assert counted["quantity"] == -3 and counted["balance"] == 15
    assert store.get(f"{API}/items/", {"low": "1"}).json()["count"] == 1
    detail = store.get(f"{url}/").json()
    assert [m["kind"] for m in detail["movements"]][:2] == ["adjusted", "written_off"]
    assert store.delete(f"{url}/").json()["code"] == "has_movements"

    # A teacher sees the catalogue (not the movements) and can't record stock.
    teacher_client = sign_in(setup["accounts"]["teacher"])
    assert "movements" not in teacher_client.get(f"{url}/").json()
    assert (
        teacher_client.post(f"{url}/received/", {"quantity": 1}, format="json").status_code == 403
    )
    mine = teacher_client.get(f"{API}/movements/").json()
    assert [m["quantity"] for m in mine["results"]] == [-130]


def test_student_items_are_charged_on_the_fees_invoice(setup, sign_in, year):
    store = sign_in(setup["accounts"]["store"])
    item = _item(store, name="School sweater", category="Uniforms", price="85.00", opening=10)
    efua = setup["efua"]
    url = f"{API}/items/{item['id']}"
    # No invoice yet: the charge is kept on the issue for later.
    early = store.post(
        f"{url}/issued/", {"quantity": 1, "student": str(efua.public_id)}, format="json"
    ).json()
    assert early["charge"] == "85.00" and early["charged_on_invoice"] == ""
    retry = store.post(f"{API}/movements/{early['id']}/charge/")
    assert retry.json()["code"] == "no_invoice"

    invoice = Invoice.objects.create(
        number="INV-2026-0001",
        student=efua,
        term=year.terms.get(number=1),
        issued_on=year.starts_on,
        total=Decimal("1000.00"),
    )
    InvoiceLine.objects.create(
        invoice=invoice, description="Tuition", amount=Decimal("1000.00"), kind="item"
    )
    charged = store.post(f"{API}/movements/{early['id']}/charge/").json()
    assert charged["charged_on_invoice"] == "INV-2026-0001"
    two = store.post(
        f"{url}/issued/", {"quantity": 2, "student": str(efua.public_id)}, format="json"
    ).json()
    assert two["charge"] == "170.00" and two["charged_on_invoice"] == "INV-2026-0001"
    free = store.post(
        f"{url}/issued/",
        {"quantity": 1, "student": str(efua.public_id), "charge": False},
        format="json",
    ).json()
    assert free["charge"] is None
    invoice.refresh_from_db()
    assert invoice.total == Decimal("1255.00")
    assert store.get(f"{API}/movements/", {"student": str(efua.public_id)}).json()["count"] == 3


def test_staff_requests(setup, sign_in):
    store = sign_in(setup["accounts"]["store"])
    books = _item(store)
    chalk = _item(store, name="Chalk (box)", unit="boxes", price=None, opening=3, reorder_level=0)
    teacher = sign_in(setup["accounts"]["teacher"])
    asked = teacher.post(
        f"{API}/requests/",
        {
            "lines": [{"item": books["id"], "quantity": 40}, {"item": chalk["id"], "quantity": 5}],
            "purpose": "JHS 1A for the term",
        },
        format="json",
    )
    assert asked.status_code == 201, asked.json()
    found = asked.json()
    bell = Notification.objects.filter(recipient=setup["accounts"]["store"].user).latest("pk")
    assert bell.title == "Store request · Kojo Asare"
    assert "Chalk (box) × 5" in bell.body
    assert teacher.get(f"{API}/requests/").json()["count"] == 1
    parent = sign_in(setup["accounts"]["parent"])
    assert parent.post(f"{API}/requests/", {"lines": []}, format="json").status_code == 403

    lines = {line["item"]["name"]: line["id"] for line in found["lines"]}
    issue = f"{API}/requests/{found['id']}/issue/"
    too_many = store.post(
        issue,
        {"lines": [{"line": lines["Chalk (box)"], "quantity": 5}]},
        format="json",
    )
    assert too_many.json()["code"] == "not_enough"
    done = store.post(
        issue,
        {
            "lines": [
                {"line": lines["Exercise book (A4)"], "quantity": 40},
                {"line": lines["Chalk (box)"], "quantity": 3},
            ],
            "note": "Two boxes of chalk to follow.",
        },
        format="json",
    ).json()
    assert done["status"] == "issued"
    assert {line["item"]["name"]: line["issued"] for line in done["lines"]} == {
        "Exercise book (A4)": 40,
        "Chalk (box)": 3,
    }
    assert Item.objects.get(public_id=chalk["id"]).quantity == 0
    told = Notification.objects.filter(recipient=setup["accounts"]["teacher"].user).latest("pk")
    assert told.title == "Your store request is ready" and "Chalk (box) × 3" in told.body
    assert teacher.post(f"{API}/requests/{found['id']}/cancel/").status_code == 409

    again = teacher.post(
        f"{API}/requests/", {"lines": [{"item": books["id"], "quantity": 1}]}, format="json"
    ).json()
    declined = store.post(
        f"{API}/requests/{again['id']}/decline/", {"note": "Collect from the HoD."}, format="json"
    ).json()
    assert declined["status"] == "declined"


def test_the_asset_register(setup, sign_in):
    store = sign_in(setup["accounts"]["store"])
    made = store.post(
        f"{API}/assets/",
        {"name": "HP ProBook laptop", "category": "ICT", "location": "ICT lab", "cost": "6500"},
        format="json",
    ).json()
    assert made["tag"] == "AST-00001"
    second = store.post(f"{API}/assets/", {"name": "Projector"}, format="json").json()
    assert second["tag"] == "AST-00002"
    clash = store.post(f"{API}/assets/", {"name": "X", "tag": "ast-00001"}, format="json")
    assert clash.json()["code"] == "tag_taken"

    teacher = str(setup["teacher"].public_id)
    changed = store.patch(
        f"{API}/assets/{made['id']}/",
        {"custodian": teacher, "location": "Staff room", "condition": "poor"},
        format="json",
    ).json()
    assert {h["text"] for h in changed["history"]} == {
        "Added to the register",
        "Moved to Staff room",
        "Given to Kojo Asare",
        "Condition: poor",
    }
    assert store.get(f"{API}/assets/", {"attention": "1"}).json()["count"] == 1
    store.patch(f"{API}/assets/{second['id']}/", {"status": "disposed"}, format="json")
    assert store.get(f"{API}/assets/").json()["count"] == 1
    assert store.get(f"{API}/assets/", {"status": "all"}).json()["count"] == 2

    # The teacher sees the laptop in their care, and nothing else.
    client = sign_in(setup["accounts"]["teacher"])
    theirs = client.get(f"{API}/assets/").json()["results"]
    assert [a["tag"] for a in theirs] == ["AST-00001"]
    assert client.get(f"{API}/assets/{second['id']}/").status_code == 404

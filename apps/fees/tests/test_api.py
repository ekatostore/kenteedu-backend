"""Fees API against the test school database: fee structures, discounts and scholarships,
generating invoices (with siblings, opt-ins and carried balances), recording and reversing
payments, receipts, defaulters, reminders, payment plans, late fees and the parent view."""

from datetime import date, timedelta

import pytest
from django.core.cache import cache
from django.utils import timezone

from apps.fees.models import Invoice
from apps.fees.services import discounts
from apps.fees.services import invoices as invoice_service
from apps.notifications.models import Notification
from apps.people.models import Enrollment, Guardian, Student, StudentGuardian

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])

API = "/api/v1/fees"
MOTHER, FATHER = "+233207113020", "+233244111222"
ITEMS = [
    {"name": "Tuition", "amount": "1250.00", "is_tuition": True},
    {"name": "ICT", "amount": "150.00"},
    {"name": "PTA levy", "amount": "50.00", "who_pays": "family"},
    {"name": "Feeding", "amount": "400.00", "who_pays": "opted_in"},
    {"name": "School bus", "amount": "350.00", "who_pays": "transport"},
]


def _today():
    return timezone.localdate()


@pytest.fixture
def pupils(classes, year):
    """JHS 1A: Efua (12) and her brother Kofi (10), who share a mother, and Yaw, whose
    father is his guardian. Primary 5A: Ama (no fee structure for her level)."""
    jhs, p5 = classes["JHS 1A"], classes["Primary 5A"]
    mother = Guardian.objects.create(full_name="Akosua Boateng", phone=MOTHER)
    father = Guardian.objects.create(full_name="Kwesi Darko", phone=FATHER)
    made = {}
    for i, (first, last, born, school_class, guardian) in enumerate(
        [
            ("Efua", "Boateng", date(2014, 3, 2), jhs, mother),
            ("Kofi", "Boateng", date(2016, 5, 9), jhs, mother),
            ("Yaw", "Darko", date(2014, 8, 21), jhs, father),
            ("Ama", "Owusu", date(2016, 1, 4), p5, None),
        ]
    ):
        student = Student.objects.create(
            admission_number=f"NB-2024-02{i}",
            first_name=first,
            last_name=last,
            gender="female" if first in ("Efua", "Ama") else "male",
            date_of_birth=born,
            admission_date=year.starts_on,
        )
        Enrollment.objects.create(
            student=student, year=year, school_class=school_class, enrolled_on=year.starts_on
        )
        if guardian is not None:
            StudentGuardian.objects.create(student=student, guardian=guardian, is_primary=True)
        made[first] = student
    made["mother"], made["father"] = mother, father
    return made


@pytest.fixture
def term(year):
    return year.terms.get(number=1)


@pytest.fixture
def accountant(member, sign_in):
    return sign_in(member("accountant", name="Kwame Asante"))


@pytest.fixture
def admin_account(member):
    return member("school_admin", name="Ama Owusu")


@pytest.fixture
def admin(admin_account, sign_in):
    return sign_in(admin_account)


def _structure(client, term, classes, **overrides):
    body = {
        "name": "JHS fees · Term 1",
        "term": str(term.public_id),
        "levels": [str(classes["JHS 1A"].level.public_id)],
        "due_on": (_today() - timedelta(days=40)).isoformat(),
        "status": "active",
        "late_fee": "50.00",
        "items": ITEMS,
        **overrides,
    }
    return client.post(f"{API}/structures/", body, format="json")


@pytest.fixture
def structure(accountant, term, classes):
    response = _structure(accountant, term, classes)
    assert response.status_code == 201, response.json()
    return response.json()


@pytest.fixture
def billed(accountant, admin, structure, pupils, term):
    """Sibling 10%, Yaw's 50% tuition scholarship (approved), Yaw takes Feeding; then the
    term's invoices are generated and sent."""
    sibling = accountant.post(
        f"{API}/discounts/",
        {"name": "Sibling discount", "rule": "sibling", "value": "10"},
        format="json",
    ).json()
    admin.post(f"{API}/discounts/{sibling['id']}/approve/")
    scholarship = accountant.post(
        f"{API}/discounts/",
        {
            "name": "Academic scholarship",
            "value": "50",
            "applies_to": "tuition",
            "needs_approval": True,
            "students": [str(pupils["Yaw"].public_id)],
        },
        format="json",
    ).json()
    admin.post(f"{API}/discounts/{scholarship['id']}/approve/")
    accountant.post(
        f"{API}/opt-ins/",
        {"student": str(pupils["Yaw"].public_id), "item_name": "Feeding", "opted_in": True},
        format="json",
    )
    response = accountant.post(
        f"{API}/invoices/generate/", {"term": str(term.public_id)}, format="json"
    )
    assert response.status_code == 202, response.json()
    return {i.student.first_name: i for i in Invoice.objects.select_related("student")}


def _record(client, invoice, amount, **extra):
    body = {
        "invoice": str(invoice.public_id),
        "amount": amount,
        "method": "momo",
        "network": "mtn",
        "reference": "7712345678",
        **extra,
    }
    return client.post(f"{API}/payments/", body, format="json")


# --- fee structures ---------------------------------------------------------------------------


def test_terms_the_fees_office_chooses_from(accountant, term, year):
    response = accountant.get(f"{API}/terms/")
    assert response.status_code == 200, response.json()
    body = response.json()
    assert body["current"] == str(term.public_id)
    assert [t["id"] for t in body["results"]] == [str(term.public_id)]
    assert body["results"][0]["name"] == "Term 1"


def test_fee_structures(accountant, structure, term, classes, year):
    assert structure["required_total"] == "1450.00"
    assert [i["who_pays"] for i in structure["items"]] == [
        "all",
        "all",
        "family",
        "opted_in",
        "transport",
    ]
    assert structure["items"][3]["required"] is False  # optional items are never required

    clash = _structure(accountant, term, classes, name="JHS fees (again)")
    assert clash.status_code == 409 and clash.json()["code"] == "levels_taken"
    draft = _structure(accountant, term, classes, name="JHS draft", status="draft")
    assert draft.status_code == 201

    twice = _structure(
        accountant,
        term,
        classes,
        name="Bad",
        status="draft",
        items=[{"name": "ICT", "amount": "1"}, {"name": "ict", "amount": "2"}],
    )
    assert twice.status_code == 400

    second = year.terms.create(
        number=2, name="Term 2", starts_on=date(2027, 1, 6), ends_on=date(2027, 4, 9)
    )
    copied = accountant.post(
        f"{API}/structures/{structure['id']}/copy/",
        {"term": str(second.public_id)},
        format="json",
    ).json()
    assert copied["name"] == "JHS fees · Term 2" and copied["status"] == "draft"
    assert copied["required_total"] == "1450.00" and copied["late_fee"] == "50.00"

    listed = accountant.get(f"{API}/structures/", {"term": str(term.public_id)}).json()
    assert {s["name"] for s in listed} == {"JHS fees · Term 1", "JHS draft"}
    gone = accountant.delete(f"{API}/structures/{draft.json()['id']}/")
    assert gone.status_code == 204


# --- discounts and invoices -------------------------------------------------------------------


def test_scholarships_need_the_head_teachers_approval(accountant, admin, pupils, term):
    made = accountant.post(
        f"{API}/discounts/",
        {
            "name": "Bursary",
            "kind": "fixed",
            "value": "500",
            "needs_approval": True,
            "students": [str(pupils["Yaw"].public_id)],
        },
        format="json",
    ).json()
    assert made["description"] == "GH₵ 500" and made["rule_label"]
    listed = accountant.get(f"{API}/discounts/", {"term": str(term.public_id)}).json()
    assert listed["waiting_approval"] == 1 and listed["can_approve"] is False
    refused = accountant.post(f"{API}/discounts/{made['id']}/approve/")
    assert refused.status_code == 403
    assert admin.post(f"{API}/discounts/{made['id']}/approve/").json() == {"approved": 1}
    detail = admin.get(f"{API}/discounts/{made['id']}/").json()
    assert detail["students"][0]["approved"] is True

    bad = accountant.post(f"{API}/discounts/", {"name": "Too much", "value": "120"}, format="json")
    assert bad.status_code == 400


def test_every_discount_the_fees_office_adds_waits_for_a_school_admin(
    accountant, admin, admin_account, pupils, term
):
    made = accountant.post(
        f"{API}/discounts/",
        {"name": "Staff children", "rule": "staff_child", "value": "25"},
        format="json",
    ).json()
    assert made["awaiting_approval"] is True and made["needs_approval"] is True
    assert discounts.for_term(term) == []  # applies to nobody yet
    listed = accountant.get(f"{API}/discounts/", {"term": str(term.public_id)}).json()
    assert listed["waiting_approval"] == 1
    bell = Notification.objects.filter(recipient=admin_account.user).latest("pk")
    assert bell.title == "Discount to approve · Staff children"
    assert bell.body == "Kwame Asante added it: 25%"

    assert admin.post(f"{API}/discounts/{made['id']}/approve/").json() == {"approved": 1}
    approved = admin.get(f"{API}/discounts/{made['id']}/").json()
    assert approved["awaiting_approval"] is False and approved["approved_by"] == "Ama Owusu"
    assert [d.name for d in discounts.for_term(term)] == ["Staff children"]

    # A new name doesn't need approving again; a new value does.
    accountant.patch(f"{API}/discounts/{made['id']}/", {"name": "Staff kids"}, format="json")
    assert admin.get(f"{API}/discounts/{made['id']}/").json()["awaiting_approval"] is False
    accountant.patch(f"{API}/discounts/{made['id']}/", {"value": "50"}, format="json")
    assert admin.get(f"{API}/discounts/{made['id']}/").json()["awaiting_approval"] is True

    # What a School Admin adds applies at once, students included.
    own = admin.post(
        f"{API}/discounts/",
        {"name": "Bursary", "value": "30", "students": [str(pupils["Kofi"].public_id)]},
        format="json",
    ).json()
    assert own["awaiting_approval"] is False
    assert admin.get(f"{API}/discounts/{own['id']}/").json()["students"][0]["approved"] is True


def test_preview_then_generate_invoices(accountant, admin, structure, pupils, term, sms_outbox):
    sibling = accountant.post(
        f"{API}/discounts/",
        {"name": "Sibling discount", "rule": "sibling", "value": "10"},
        format="json",
    ).json()
    admin.post(f"{API}/discounts/{sibling['id']}/approve/")
    scholarship = accountant.post(
        f"{API}/discounts/",
        {
            "name": "Academic scholarship",
            "value": "50",
            "applies_to": "tuition",
            "needs_approval": True,
            "students": [str(pupils["Yaw"].public_id)],
        },
        format="json",
    ).json()
    accountant.post(
        f"{API}/opt-ins/",
        {"student": str(pupils["Yaw"].public_id), "item_name": "Feeding", "opted_in": True},
        format="json",
    )
    # Before approval Yaw has no scholarship: 1450 + 1260 (Kofi: no PTA, 10% off) + 1850.
    before = accountant.get(f"{API}/invoices/preview/", {"term": str(term.public_id)}).json()
    assert before["students"] == 3 and before["total"] == "4560.00"
    admin.post(f"{API}/discounts/{scholarship['id']}/approve/")
    preview = accountant.get(f"{API}/invoices/preview/", {"term": str(term.public_id)}).json()
    group = preview["groups"][0]
    assert group["students"] == 3 and group["per_student"] == "1450.00"
    assert preview["total"] == "3935.00"  # Yaw: 1850 − 625 (half of tuition)
    assert group["discounts"] == "765.00" and group["with_discount"] == 2

    sent = len(sms_outbox)
    response = accountant.post(
        f"{API}/invoices/generate/", {"term": str(term.public_id)}, format="json"
    )
    assert response.status_code == 202
    rows = accountant.get(f"{API}/invoices/", {"term": str(term.public_id)}).json()
    assert rows["count"] == 3
    by_name = {r["student"]["full_name"].split()[0]: r for r in rows["results"]}
    assert by_name["Efua"]["total"] == "1450.00" and by_name["Kofi"]["total"] == "1260.00"
    assert by_name["Yaw"]["total"] == "1225.00" and by_name["Yaw"]["status"] == "overdue"
    assert by_name["Efua"]["number"].startswith(f"INV-{_today().year}-")
    texts = sms_outbox[sent:]
    assert sorted(t.recipients[0] for t in texts) == [MOTHER, MOTHER, FATHER]
    assert any("Kofi's Term 1 fees are GHS 1,260.00" in t.message for t in texts)

    detail = accountant.get(f"{API}/invoices/{by_name['Kofi']['id']}/").json()
    assert [(ln["description"], ln["amount"]) for ln in detail["lines"]] == [
        ("Tuition", "1250.00"),
        ("ICT", "150.00"),
        ("Sibling discount", "-140.00"),
    ]
    assert detail["sent_at"] is not None

    # Running it again bills nobody twice.
    accountant.post(f"{API}/invoices/generate/", {"term": str(term.public_id)}, format="json")
    assert Invoice.objects.count() == 3 and len(sms_outbox) == sent + 3


def test_generating_needs_an_active_structure(accountant, term, pupils):
    response = accountant.post(
        f"{API}/invoices/generate/", {"term": str(term.public_id)}, format="json"
    )
    assert response.status_code == 400 and response.json()["code"] == "no_structure"


# --- payments ---------------------------------------------------------------------------------


def test_record_a_payment_and_send_the_receipt(
    accountant, admin_account, billed, sms_outbox, sign_in
):
    efua = billed["Efua"]
    missing = _record(accountant, efua, "450.00", reference="")
    assert missing.status_code == 400 and "reference" in missing.json()
    too_much = _record(accountant, efua, "2000.00")
    assert too_much.status_code == 400 and "amount" in too_much.json()

    before = len(sms_outbox)
    response = _record(accountant, efua, "450.00")
    assert response.status_code == 201, response.json()
    body = response.json()
    assert body["payment"]["receipt_number"] == f"RC-{_today().year}-0001"
    assert body["payment"]["method_label"] and body["payment"]["network_label"] == "MTN"
    assert body["invoice"]["paid"] == "450.00" and body["invoice"]["balance"] == "1000.00"
    receipt = sms_outbox[before:]
    assert [t.recipients for t in receipt] == [[MOTHER]]
    assert "we received GHS 450.00 for Efua" in receipt[0].message
    assert "Balance now GHS 1,000.00" in receipt[0].message
    # The head teacher sees it in the app.
    assert Notification.objects.filter(
        recipient=admin_account.user, event="fees.payment_received"
    ).exists()

    again = _record(accountant, efua, "100.00")
    assert again.status_code == 409 and again.json()["code"] == "duplicate_reference"

    payment_id = body["payment"]["id"]
    pdf = accountant.get(f"{API}/payments/{payment_id}/receipt/")
    assert pdf.status_code == 200 and pdf["Content-Type"] == "application/pdf"
    assert pdf.content.startswith(b"%PDF")

    reversed_ = accountant.post(
        f"{API}/payments/{payment_id}/reverse/", {"reason": "Wrong child"}, format="json"
    )
    assert reversed_.json()["state"] == "reversed"
    efua.refresh_from_db()
    assert efua.paid == 0 and efua.balance == 1450
    twice = accountant.post(
        f"{API}/payments/{payment_id}/reverse/", {"reason": "Again"}, format="json"
    )
    assert twice.status_code == 409
    # Once reversed, the same reference can be recorded again (correctly this time).
    assert _record(accountant, efua, "450.00").status_code == 201

    exported = accountant.get(f"{API}/payments/export/")
    assert exported.status_code == 200 and "7712345678" in exported.content.decode("utf-8")


def test_cash_and_the_early_payment_discount(accountant, admin, billed):
    early = accountant.post(
        f"{API}/discounts/",
        {
            "name": "Early payment",
            "rule": "early_payment",
            "value": "5",
            "early_until": (_today() + timedelta(days=5)).isoformat(),
        },
        format="json",
    ).json()
    admin.post(f"{API}/discounts/{early['id']}/approve/")  # the fees office's discount waits
    yaw = billed["Yaw"]  # 1225.00; 5% off is 61.25 when the rest is paid in full in time
    response = _record(accountant, yaw, "1163.75", method="cash", network="", reference="")
    assert response.status_code == 201, response.json()
    assert response.json()["invoice"]["status"] == "paid"
    detail = accountant.get(f"{API}/invoices/{yaw.public_id}/").json()
    assert ("Early payment", "-61.25") in [
        (ln["description"], ln["amount"]) for ln in detail["lines"]
    ]


def test_part_payments_can_be_turned_off(accountant, billed, structure):
    accountant.patch(
        f"{API}/structures/{structure['id']}/", {"allow_part_payments": False}, format="json"
    )
    part = _record(accountant, billed["Efua"], "100.00")
    assert part.status_code == 400 and "full balance" in part.json()["detail"]
    # Structures with invoices keep their items.
    changed = accountant.patch(
        f"{API}/structures/{structure['id']}/", {"items": ITEMS[:1]}, format="json"
    )
    assert changed.status_code == 409 and changed.json()["code"] == "has_invoices"


# --- defaulters, reminders, plans, late fees ---------------------------------------------------


def test_defaulters_reminders_and_plans(accountant, billed, sms_outbox):
    listed = accountant.get(f"{API}/defaulters/").json()
    assert listed["count"] == 3
    assert listed["summary"]["owed"] == "3935.00" and listed["summary"]["over_30_days"] == 3
    assert listed["results"][0]["student"]["full_name"] == "Efua Boateng"  # owes the most

    before = len(sms_outbox)
    efua = billed["Efua"]
    one = accountant.post(f"{API}/invoices/{efua.public_id}/remind/")
    assert one.json() == {"sent": 1, "skipped": 0}
    assert "Efua's Term 1 fees balance is GHS 1,450.00" in sms_outbox[before].message
    again = accountant.post(f"{API}/invoices/{efua.public_id}/remind/")
    assert again.status_code == 409 and again.json()["code"] == "reminded_today"
    everyone = accountant.post(f"{API}/defaulters/remind/", {"all_overdue": True}, format="json")
    assert everyone.json() == {"sent": 2, "skipped": 1}
    assert accountant.get(f"{API}/defaulters/").json()["results"][0]["last_reminder"]

    later = _today() + timedelta(days=30)
    bad = accountant.put(
        f"{API}/invoices/{efua.public_id}/plan/",
        {"instalments": [{"due_on": later.isoformat(), "amount": "500.00"}]},
        format="json",
    )
    assert bad.status_code == 400 and "add up to the balance" in bad.json()["detail"]
    plan = accountant.put(
        f"{API}/invoices/{efua.public_id}/plan/",
        {
            "instalments": [
                {"due_on": later.isoformat(), "amount": "725.00"},
                {"due_on": (later + timedelta(days=30)).isoformat(), "amount": "725.00"},
            ],
            "note": "Mother called",
        },
        format="json",
    )
    assert plan.status_code == 200 and len(plan.json()["plan"]["instalments"]) == 2
    promised = accountant.get(f"{API}/defaulters/", {"promised": "1"}).json()
    assert promised["count"] == 1 and promised["results"][0]["promised"] is True

    exported = accountant.get(f"{API}/defaulters/export/")
    assert "Efua Boateng" in exported.content.decode("utf-8")


def test_late_fees_are_added_once(billed):
    assert invoice_service.add_late_fees() == 3
    assert invoice_service.add_late_fees() == 0
    kofi = Invoice.objects.get(pk=billed["Kofi"].pk)
    assert str(kofi.total) == "1310.00"
    assert kofi.lines.filter(kind="late_fee").count() == 1


def test_carry_balances_into_the_next_term_and_cancel(accountant, billed, structure, year):
    efua = billed["Efua"]
    assert _record(accountant, efua, "450.00").status_code == 201
    cancel = accountant.post(
        f"{API}/invoices/{efua.public_id}/cancel/", {"reason": "Test"}, format="json"
    )
    assert cancel.status_code == 409 and cancel.json()["code"] == "has_payments"

    second = year.terms.create(
        number=2, name="Term 2", starts_on=date(2027, 1, 6), ends_on=date(2027, 4, 9)
    )
    copied = accountant.post(
        f"{API}/structures/{structure['id']}/copy/",
        {"term": str(second.public_id)},
        format="json",
    ).json()
    accountant.patch(f"{API}/structures/{copied['id']}/", {"status": "active"}, format="json")
    accountant.post(
        f"{API}/invoices/generate/",
        {"term": str(second.public_id), "send": False},
        format="json",
    )
    new = Invoice.objects.get(student=efua.student, term=second)
    assert new.lines.get(kind="carried").amount == 1000  # 1450 − 450
    assert str(new.total) == "2450.00"
    efua.refresh_from_db()
    assert efua.state == "carried" and efua.carried_to == new and efua.balance == 0

    undone = accountant.post(
        f"{API}/invoices/{new.public_id}/cancel/", {"reason": "Wrong term"}, format="json"
    )
    assert undone.json()["status"] == "cancelled"
    efua.refresh_from_db()
    assert efua.state == "issued" and efua.balance == 1000


def test_overview(accountant, billed):
    _record(accountant, billed["Efua"], "450.00")
    data = accountant.get(f"{API}/overview/", {"term": str(billed["Efua"].term.public_id)})
    body = data.json()
    assert body["expected"] == "3935.00" and body["collected"] == "450.00"
    assert body["outstanding"] == "3485.00" and body["today"]["momo"] == 1
    assert body["by_stage"][0]["name"] == "JHS fees · Term 1"
    assert body["fee_grid"]["items"][0]["name"] == "Tuition"
    invoice_pdf = accountant.get(f"{API}/invoices/{billed['Efua'].public_id}/pdf/")
    assert invoice_pdf.status_code == 200 and invoice_pdf.content.startswith(b"%PDF")


# --- parents and the module switch --------------------------------------------------------------


def test_parents_see_their_childrens_fees(accountant, billed, pupils, member, sign_in, sms_outbox):
    parent = member("parent", phone=MOTHER, email=None)
    Guardian.objects.filter(pk=pupils["mother"].pk).update(account=parent)
    family = sign_in(parent)

    before = len(sms_outbox)
    paid = _record(accountant, billed["Kofi"], "260.00").json()
    # A parent with an account gets the receipt by the channels they chose (SMS by default).
    assert [t.recipients for t in sms_outbox[before:]] == [[MOTHER]]
    assert Notification.objects.filter(recipient=parent.user).exists()

    children = family.get(f"{API}/children/").json()
    assert {c["full_name"]: c["balance"] for c in children} == {
        "Efua Boateng": "1450.00",
        "Kofi Boateng": "1000.00",
    }
    assert family.get(f"{API}/invoices/").json()["count"] == 2
    assert family.get(f"{API}/invoices/{billed['Yaw'].public_id}/").status_code == 404
    receipt = family.get(f"{API}/payments/{paid['payment']['id']}/receipt/")
    assert receipt.status_code == 200
    assert family.get(f"{API}/overview/").status_code == 403
    assert _record(family, billed["Kofi"], "100.00", reference="999").status_code == 403


def test_fees_is_an_optional_module(accountant, school):
    school.allowed_modules = ["library"]
    school.save(update_fields=["allowed_modules"])
    cache.clear()
    response = accountant.get(f"{API}/invoices/")
    assert response.status_code == 403 and response.json()["code"] == "module_off"


def test_find_an_invoice_by_any_part_of_the_name_or_the_class(accountant, billed, pupils):
    Student.objects.filter(pk=pupils["Efua"].pk).update(middle_name="Serwaa")

    def found(q):
        rows = accountant.get(f"{API}/invoices/", {"q": q, "status": "owing"}).json()["results"]
        return sorted(r["student"]["full_name"] for r in rows)

    assert found("Serwaa") == ["Efua Serwaa Boateng"]
    assert found("efua boateng") == ["Efua Serwaa Boateng"]
    assert found("Boateng JHS 1A") == ["Efua Serwaa Boateng", "Kofi Boateng"]
    assert found(billed["Yaw"].number) == ["Yaw Darko"]
    assert found("Primary") == []

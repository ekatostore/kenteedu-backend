"""Console billing (02/07, 02/08, 02/14): pricing, invoices and their cards, recording a
payment with proof, reminders, voiding, reversing, subscriptions, renewals, the overview,
and who may do what."""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from apps.billing.models import AddOn, BillingPolicy, Invoice
from apps.billing.services import invoicing, lifecycle
from apps.tenancy.models import Plan, Subscription

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])

BASE = "/api/v1/console/billing"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


@pytest.fixture
def issued(term_subscription, students, school):
    """Term 2's invoice for 384 students (GH₵ 9,600), as on 02/14."""
    students(384)
    lifecycle.run(today=date(2026, 12, 4))
    return Invoice.objects.get(school=school, kind=Invoice.Kind.PERIOD)


def test_who_may_see_and_change_billing(billing_console, issued):
    support, _ = billing_console("support")
    assert support.get(f"{BASE}/invoices/").status_code == 403
    developer, _ = billing_console("developer")
    assert developer.get(f"{BASE}/pricing/").status_code == 403
    billing, _ = billing_console("billing")
    assert billing.get(f"{BASE}/invoices/").status_code == 200


def test_plans_and_pricing(billing_console, term_subscription):
    client, _ = billing_console("billing")
    body = client.get(f"{BASE}/pricing/").json()
    plans = {p["code"]: p for p in body["plans"]}
    assert plans["term"]["price_per_student"] == "25.00"
    assert plans["term"]["minimum_charge"] == "2500.00"
    assert plans["term"]["free_sms_credits"] == 10_000
    assert plans["term"]["schools"] == 1
    assert plans["yearly"]["blurb"] == "Billed once at the start of the academic year · saves 13%"
    assert body["policy"]["after_grace"] == "read_only"
    assert [a["price_display"] for a in body["addons"]] == [
        "GH₵ 250",
        "GH₵ 120 / term",
        "GH₵ 300 / year",
        "From GH₵ 1,500",
    ]

    saved = client.put(
        f"{BASE}/pricing/",
        {
            "plans": [{"code": "term", "price_per_student": "27.50", "grace_days": 21}],
            "policy": {"after_grace": "lock", "tax_lines": [{"name": "VAT", "percent": "15"}]},
        },
        format="json",
    )
    assert saved.status_code == 200, saved.json()
    assert Plan.objects.get(code="term").price_per_student == Decimal("27.50")
    policy = BillingPolicy.current()
    assert policy.after_grace == "lock" and policy.tax_lines == [
        {"name": "VAT", "percent": "15.00"}
    ]
    # Switching every plan off isn't allowed.
    client.put(
        f"{BASE}/pricing/", {"plans": [{"code": "yearly", "is_active": False}]}, format="json"
    )
    last = client.put(
        f"{BASE}/pricing/", {"plans": [{"code": "term", "is_active": False}]}, format="json"
    )
    assert last.status_code == 400 and last.json()["code"] == "last_plan"

    made = client.post(
        f"{BASE}/plans/",
        {
            "code": "half",
            "label": "Half-year plan",
            "per": "term",
            "price_per_student": "45",
            "grace_days": 14,
        },
        format="json",
    )
    assert made.status_code == 201 and made.json()["schools"] == 0
    added = client.post(
        f"{BASE}/addons/",
        {"name": "Training day", "price": "800", "charge": "once", "applies_to": "none"},
        format="json",
    )
    assert added.status_code == 201 and added.json()["applies_to_label"] == "One-off"


def test_invoice_list_cards_and_filters(billing_console, issued):
    client, _ = billing_console("billing")
    body = client.get(f"{BASE}/invoices/").json()
    assert body["count"] == 1
    row = body["results"][0]
    assert row["number"] == issued.number and row["total"] == "9600.00"
    assert row["status"] in {"sent", "overdue"}
    assert set(body["stats"]) == {"billed", "collected", "outstanding", "yearly_revenue"}
    assert body["stats"]["outstanding"]["amount"] == "9600.00"
    assert body["stats"]["outstanding"]["schools"] == 1
    assert client.get(f"{BASE}/invoices/", {"status": "paid"}).json()["count"] == 0
    assert client.get(f"{BASE}/invoices/", {"q": "northbridge"}).json()["count"] == 1

    export = client.get(f"{BASE}/invoices/export/")
    text = b"".join(export.streaming_content).decode("utf-8-sig")
    assert text.splitlines()[0].startswith("Invoice,School,Subdomain,Plan")
    assert issued.number in text


def test_invoice_detail_record_payment_with_proof(billing_console, issued, commits):
    client, staff = billing_console("billing")
    detail = client.get(f"{BASE}/invoices/{issued.number}/").json()
    assert detail["lines"][0]["description"].startswith("Term plan — Term 2 · 2026/27")
    assert detail["lines"][0]["quantity"] == 384 and detail["lines"][0]["unit_price"] == "25.00"
    assert detail["record_defaults"]["amount"] == "9600.00"
    assert detail["history"][0]["text"] == "Invoice issued and emailed"
    url = f"{BASE}/invoices/{issued.number}/payments/"
    today = timezone.localdate().isoformat()

    too_much = client.post(
        url,
        {"amount": "9700", "received_on": today, "method": "bank", "reference": "X1"},
        format="multipart",
    )
    assert too_much.status_code == 400 and too_much.json()["code"] == "more_than_balance"
    no_ref = client.post(
        url, {"amount": "100", "received_on": today, "method": "bank"}, format="multipart"
    )
    assert no_ref.status_code == 400 and "reference" in no_ref.json()
    bad_file = client.post(
        url,
        {
            "amount": "100",
            "received_on": today,
            "method": "bank",
            "reference": "X2",
            "proof": SimpleUploadedFile("slip.exe", b"MZ..."),
        },
        format="multipart",
    )
    assert bad_file.status_code == 400 and bad_file.json()["code"] == "invalid_file"

    mail.outbox.clear()
    paid = client.post(
        url,
        {
            "amount": "9600.00",
            "received_on": today,
            "method": "bank",
            "reference": "GCB-TRF-88120917",
            "restore_access": "true",
            "email_receipt": "true",
            "proof": SimpleUploadedFile("slip.png", PNG, content_type="image/png"),
        },
        format="multipart",
    )
    assert paid.status_code == 201, paid.json()
    body = paid.json()
    assert body["invoice"]["status"] == "paid" and body["invoice"]["balance"] == "0.00"
    assert body["payment"]["has_proof"] is True
    assert body["payment"]["recorded_by"] == staff.user.full_name
    assert any(m.subject.startswith("Receipt") for m in mail.outbox)
    assert body["invoice"]["history"][-1]["text"].startswith("Payment of GH₵ 9,600.00 received")

    proof = client.get(f"{BASE}/payments/{body['payment']['id']}/proof/")
    assert proof.status_code == 200 and proof.content == PNG
    again = client.post(
        url,
        {"amount": "1", "received_on": today, "method": "bank", "reference": "GCB-TRF-88120917"},
        format="multipart",
    )
    assert again.status_code == 400  # nothing left to pay; same reference anyway

    # Reversing, then voiding.
    void = client.post(
        f"{BASE}/invoices/{issued.number}/void/", {"reason": "Wrong count"}, format="json"
    )
    assert void.status_code == 400 and void.json()["code"] == "has_payments"
    reversed_ = client.post(
        f"{BASE}/payments/{body['payment']['id']}/reverse/",
        {"reason": "Bank recalled it"},
        format="json",
    )
    assert reversed_.status_code == 200 and reversed_.json()["state"] == "reversed"
    voided = client.post(
        f"{BASE}/invoices/{issued.number}/void/", {"reason": "Wrong count"}, format="json"
    ).json()
    assert voided["status"] == "void"
    listed = client.get(f"{BASE}/payments/").json()
    assert listed["count"] == 1 and listed["results"][0]["state"] == "reversed"


def test_reminders_once_a_day(billing_console, issued, sms_outbox):
    client, _ = billing_console("billing")
    first = client.post(f"{BASE}/invoices/{issued.number}/remind/")
    assert first.status_code == 200
    assert first.json()["history"][-1]["text"] == "Reminder 1 (SMS & email)"
    assert issued.number in sms_outbox[-1].message
    second = client.post(f"{BASE}/invoices/{issued.number}/remind/")
    assert second.status_code == 409 and second.json()["code"] == "already_reminded"
    bulk = client.post(f"{BASE}/invoices/send-reminders/", {}, format="json").json()
    assert bulk == {"sent": 0, "already_reminded_today": 1}


def test_invoice_pdf(billing_console, issued):
    client, _ = billing_console("billing")
    response = client.get(f"{BASE}/invoices/{issued.number}/pdf/")
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf"
    assert response.content[:5] == b"%PDF-"


def test_create_custom_invoice_with_an_add_on(billing_console, term_subscription, school):
    client, _ = billing_console("billing")
    AddOn.ensure_defaults()
    migration = AddOn.objects.get(name="Data migration from old system")
    response = client.post(
        f"{BASE}/invoices/",
        {
            "school": str(school.public_id),
            "kind": "custom",
            "addons": [{"addon": str(migration.public_id), "quantity": 1}],
            "items": [{"description": "Extra training day", "quantity": 1, "unit_price": "800"}],
            "due_on": (timezone.localdate() + timedelta(days=14)).isoformat(),
            "send": False,
        },
        format="json",
    )
    assert response.status_code == 201, response.json()
    assert response.json()["total"] == "2300.00"
    assert response.json()["kind"] == "custom"


def test_subscriptions_renewals_and_overview(billing_console, issued, school):
    client, _ = billing_console("billing")
    subs = client.get(f"{BASE}/subscriptions/").json()
    assert subs["count"] == 1
    row = subs["results"][0]
    assert row["plan"]["code"] == "term" and row["balance"] == "9600.00"

    changed = client.patch(
        f"{BASE}/subscriptions/{school.public_id}/",
        {"next_plan": "yearly", "discount": "early_adopter"},
        format="json",
    )
    assert changed.status_code == 200
    assert changed.json()["next_plan"]["code"] == "yearly"
    assert Subscription.objects.get(school=school).discount == "early_adopter"

    # The unpaid Term 2 invoice was re-issued on the Yearly plan.
    replacement = Invoice.objects.get(pk=issued.pk).replaced_by
    assert replacement.plan.code == "yearly" and replacement.students == 384
    assert replacement.period_label == "Term 2 2026/27 – Term 1 2027/28"
    assert [line.kind for line in replacement.lines.all()] == ["plan", "discount"]

    renewals = client.get(f"{BASE}/renewals/", {"from": "2026-12-01", "to": "2026-12-31"}).json()
    assert renewals["renewals"][0]["renews_on"] == "2026-12-18"
    assert renewals["renewals"][0]["invoice"] == replacement.number
    assert renewals["renewals"][0]["status"] in {"invoice_sent", "overdue"}

    overview = client.get("/api/v1/console/overview/").json()["billing"]
    assert {m["code"]: m["schools"] for m in overview["plan_mix"]}["term"] == 1
    support, _ = billing_console("support")
    assert support.get("/api/v1/console/overview/").json()["billing"] is None


def test_next_period_invoice_by_hand(billing_console, term_subscription, students, school):
    students(10)
    client, _ = billing_console("billing")
    made = client.post(
        f"{BASE}/invoices/",
        {"school": str(school.public_id), "kind": "next_period", "send": False},
        format="json",
    )
    assert made.status_code == 201, made.json()
    assert made.json()["period"] == "Term 2 · 2026/27"
    twice = client.post(
        f"{BASE}/invoices/", {"school": str(school.public_id), "kind": "next_period"}, format="json"
    )
    assert twice.status_code == 400 and twice.json()["code"] == "already_invoiced"
    assert invoicing.unpaid().filter(school=school).count() == 1

"""A school's billing API (09/07, 09/08) and the Paystack webhook, with Paystack played by
FakeGateway. Dates come from the real calendar here, so the subscription is set up around
today."""

import hashlib
import hmac
import json
from datetime import timedelta
from decimal import Decimal

import pytest
from django.conf import settings
from django.core import mail
from django.utils import timezone

from apps.billing.models import BillingPolicy, Checkout, Invoice, Payment
from apps.billing.paystack import FakeGateway
from apps.tenancy.models import Plan, Subscription

from .conftest import ALIAS, PlatformClient

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])

API = "/api/v1/billing"


@pytest.fixture
def current(school, year, students):
    """Today is inside a 120-day term; the next one is set up too."""
    today = timezone.localdate()
    term = year.terms.get(number=1)
    term.starts_on, term.ends_on = today - timedelta(days=60), today + timedelta(days=20)
    term.save()
    year.terms.create(
        number=2,
        name="Term 2",
        starts_on=today + timedelta(days=40),
        ends_on=today + timedelta(days=130),
    )
    year.terms.create(
        number=3,
        name="Term 3",
        starts_on=today + timedelta(days=150),
        ends_on=today + timedelta(days=240),
    )
    sub = Subscription.objects.get(school=school)
    sub.plan = Plan.objects.get(code="term")
    sub.status = Subscription.Status.ACTIVE
    sub.trial_ends_on = None
    sub.starts_on = term.starts_on
    sub.period_starts_on, sub.renews_on = term.starts_on, term.ends_on
    sub.save()
    students(1248)
    return sub


@pytest.fixture
def admin(member, sign_in):
    return sign_in(member("school_admin", name="Ama Owusu"))


def test_subscription_page(current, admin, member, sign_in):
    body = admin.get(f"{API}/").json()
    assert body["subscription"]["plan"]["code"] == "term"
    assert body["subscription"]["renews_on"] == current.renews_on.isoformat()
    upcoming = body["subscription"]["next_invoice"]
    assert upcoming["estimate"] is True and upcoming["amount"] == "31200.00"  # 1,248 × 25
    cards = {p["code"]: p for p in body["plans"]}
    assert cards["term"]["current"] is True and cards["term"]["price_display"] == "GH₵ 25"
    assert cards["yearly"]["saving_percent"] == 13
    assert cards["yearly"]["features"][0] == "Save GH₵ 10 per student (13%)"
    assert body["payment"]["online"] is True
    assert body["billing_details"]["email"] == "a.owusu@northbridge.edu.gh"
    assert "Fees module" in body["footnote"]
    # Teachers can't see it.
    teacher = sign_in(member("teacher"))
    assert teacher.get(f"{API}/").status_code == 403


def test_quote_for_switching_to_yearly(current, admin):
    body = admin.get(f"{API}/quote/", {"plan": "yearly", "students": 1248}).json()
    assert body["total"] == "81120.00"
    assert body["period"]["starts_on"] == (current.renews_on + timedelta(days=1)).isoformat()
    assert "You save GH₵ 12,480 compared with three term invoices." in body["note"]
    assert "Switching to yearly takes effect when" in body["note"]
    too_few = admin.get(f"{API}/quote/", {"plan": "yearly", "students": 10})
    assert too_few.status_code == 400 and "1,248 active students" in too_few.json()["detail"]


def test_pay_by_mobile_money_through_paystack(current, admin, commits):
    started = admin.post(
        f"{API}/checkout/",
        {
            "plan": "term",
            "students": 1248,
            "method": "momo",
            "network": "mtn",
            "phone": "024 551 2093",
        },
        format="json",
    )
    assert started.status_code == 201, started.json()
    body = started.json()
    assert body["amount"] == "31200.00"
    reference = body["checkout"]["reference"]
    assert body["checkout"]["public_key"] == settings.PAYSTACK_PUBLIC_KEY
    sent = FakeGateway.started[reference]
    assert sent["amount"] == 3_120_000 and sent["channels"] == ["mobile_money"]
    assert sent["callback_url"].endswith(f"/settings/subscription?checkout={reference}")

    # Not paid yet.
    waiting = admin.post(f"{API}/checkout/{reference}/verify/").json()
    assert waiting["status"] == "pending"

    FakeGateway.pay(reference, fees=46_800)
    with commits():
        done = admin.post(f"{API}/checkout/{reference}/verify/").json()
    assert done["status"] == "paid" and done["receipt_number"].startswith("KR-")
    invoice = Invoice.objects.get(number=body["invoice"])
    assert invoice.amount_paid == invoice.total == Decimal("31200.00")
    payment = invoice.payments.get()
    assert (payment.source, payment.method, payment.provider_fee) == (
        "paystack",
        "momo",
        Decimal("468.00"),
    )
    assert any("Receipt" in m.subject for m in mail.outbox)
    # Asking again changes nothing.
    again = admin.post(f"{API}/checkout/{reference}/verify/").json()
    assert again["status"] == "paid" and Payment.objects.count() == 1
    page = admin.get(f"{API}/").json()
    assert page["billing_details"]["momo_number"] == "+233245512093"
    assert page["subscription"]["next_invoice"]["estimate"] is False


def _signed(body: dict) -> tuple[bytes, str]:
    raw = json.dumps(body).encode()
    signature = hmac.new(settings.PAYSTACK_SECRET_KEY.encode(), raw, hashlib.sha512).hexdigest()
    return raw, signature


def test_paystack_webhook(current, admin, commits):
    started = admin.post(
        f"{API}/checkout/", {"plan": "term", "students": 1248, "method": "card"}, format="json"
    ).json()
    reference = started["checkout"]["reference"]
    FakeGateway.pay(reference, channel="card")
    raw, signature = _signed({"event": "charge.success", "data": {"reference": reference}})
    platform = PlatformClient()
    url = f"{API}/paystack/webhook/"

    bad = platform.post(
        url, raw, content_type="application/json", HTTP_X_PAYSTACK_SIGNATURE="0" * 128
    )
    assert bad.status_code == 400
    ok = platform.post(
        url, raw, content_type="application/json", HTTP_X_PAYSTACK_SIGNATURE=signature
    )
    assert ok.status_code == 200
    checkout = Checkout.objects.get(reference=reference)
    assert checkout.status == "paid" and checkout.payment.method == "card"
    # Paystack retries: still one payment.
    platform.post(url, raw, content_type="application/json", HTTP_X_PAYSTACK_SIGNATURE=signature)
    assert Payment.objects.filter(state="recorded").count() == 1
    # Not on a school's address.
    assert (
        admin.post(
            url, raw, content_type="application/json", HTTP_X_PAYSTACK_SIGNATURE=signature
        ).status_code
        == 404
    )


def test_wrong_currency_is_never_counted(current, admin):
    started = admin.post(
        f"{API}/checkout/", {"plan": "term", "students": 1248, "method": "card"}, format="json"
    ).json()
    reference = started["checkout"]["reference"]
    FakeGateway.pay(reference, currency="NGN")
    assert admin.post(f"{API}/checkout/{reference}/verify/").json()["status"] == "failed"
    assert not Payment.objects.exists()


def test_bank_transfer_sends_the_invoice(current, admin, commits):
    policy = BillingPolicy.current()
    policy.bank_details = "GCB Bank · KenteEdu Ltd · 1234567890"
    policy.save()
    with commits():
        response = admin.post(
            f"{API}/checkout/",
            {"plan": "yearly", "students": 1300, "method": "bank"},
            format="json",
        )
    assert response.status_code == 201, response.json()
    body = response.json()
    assert body["bank_details"].startswith("GCB Bank")
    invoice = Invoice.objects.get(number=body["invoice"])
    assert invoice.plan.code == "yearly" and invoice.students == 1300
    assert invoice.total == Decimal("84500.00")  # 1,300 × 65
    assert mail.outbox[-1].subject.startswith(f"Invoice {invoice.number}")
    # It's for the next period, so the switch happens at renewal.
    sub = Subscription.objects.get(pk=current.pk)
    assert sub.plan.code == "term" and sub.next_plan.code == "yearly"

    # Changing their mind: the yearly invoice is replaced by a term one.
    again = admin.post(
        f"{API}/checkout/", {"plan": "term", "students": 1248, "method": "bank"}, format="json"
    ).json()
    replaced = Invoice.objects.get(pk=invoice.pk)
    assert replaced.state == "void" and replaced.replaced_by.number == again["invoice"]
    assert Subscription.objects.get(pk=current.pk).next_plan is None


def test_switch_at_renewal_and_billing_details(current, admin):
    body = admin.post(f"{API}/plan/", {"plan": "yearly"}, format="json").json()
    cards = {p["code"]: p for p in body["plans"]}
    assert cards["yearly"]["action"] == "switching"
    assert body["subscription"]["next_plan"]["code"] == "yearly"
    cancelled = admin.post(f"{API}/plan/", {"plan": None}, format="json").json()
    assert cancelled["subscription"]["next_plan"] is None

    details = admin.patch(
        f"{API}/details/",
        {
            "contact_name": "Abena Darko",
            "contact_role": "Accountant",
            "email": "accounts@northbridge.edu.gh",
            "tax_id": "C0012345678",
            "momo_network": "mtn",
            "momo_number": "024 551 2093",
        },
        format="json",
    ).json()
    assert details["contact_name"] == "Abena Darko"
    assert details["momo_number_display"] == "024 551 2093"
    assert details["email"] == "accounts@northbridge.edu.gh"


def test_read_only_school_can_still_renew(current, admin, school):
    from apps.tenancy import statuses
    from apps.tenancy.models import School

    record = School.objects.get(pk=school.pk)
    record.status = statuses.READ_ONLY
    record.save()
    me = admin.get("/api/v1/me/").json()
    assert me["school"]["read_only"] is True
    assert admin.post("/api/v1/academics/events/", {}, format="json").json()["code"] == (
        "school_read_only"
    )
    started = admin.post(
        f"{API}/checkout/", {"plan": "term", "students": 1248, "method": "momo"}, format="json"
    )
    assert started.status_code == 201


def test_online_payments_switched_off(current, admin, settings):
    settings.PAYMENTS_GATEWAY = ""
    response = admin.post(
        f"{API}/checkout/", {"plan": "term", "students": 1248, "method": "card"}, format="json"
    )
    assert response.status_code == 503
    assert response.json()["code"] == "online_payments_unavailable"
    assert admin.get(f"{API}/").json()["payment"]["online"] is False


def test_only_those_who_pay_see_the_subscription_banner(current, admin, member, sign_in, school):
    """Renewals and invoices are the School Admins' business with KenteEdu: teachers and
    parents never see them; while read-only, they only hear that changes are paused."""
    from apps.tenancy import statuses
    from apps.tenancy.models import School

    teacher = sign_in(member("teacher", name="Kofi Mensah"))
    parent = sign_in(member("parent", name="Akosua Boateng", email=None, phone="+233240000002"))
    for person in (teacher, parent):
        assert person.get("/api/v1/me/").json()["billing_notice"] is None

    record = School.objects.get(pk=school.pk)
    record.status = statuses.READ_ONLY
    record.save()
    for person in (teacher, parent):
        notice = person.get("/api/v1/me/").json()["billing_notice"]
        assert notice["kind"] == "paused" and notice["action"] == ""
        assert "GH₵" not in notice["message"] and "KE-" not in notice["message"]
    mine = admin.get("/api/v1/me/").json()["billing_notice"]
    assert mine is None or mine["kind"] != "paused"

"""Parents paying fees online (Paystack, played by FakeGateway): the school's settlement
account (Settings → Integrations), checkout, the parent's return, the webhook, the hourly
job, and money that can't go on its invoice."""

import hashlib
import hmac
import json
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.access.tests.conftest import PASSWORD
from apps.audit.models import AuditEvent
from apps.billing.paystack import FakeGateway, webhook_secret
from apps.fees.models import OnlineCheckout, Payment
from apps.fees.tasks import check_online_payments
from apps.people.models import Guardian
from apps.tenancy.context import use_platform_database

from .conftest import ALIAS
from .test_api import (  # noqa: F401 (fixtures)
    API,
    MOTHER,
    _record,
    accountant,
    admin,
    admin_account,
    billed,
    pupils,
    structure,
    term,
)

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])

SETTINGS = "/api/v1/settings/integrations"
MOMO = {"kind": "mobile_money", "bank_code": "MTN", "account_number": "024 123 4567"}


@pytest.fixture(autouse=True)
def _fresh():
    FakeGateway.reset()
    cache.clear()
    yield
    FakeGateway.reset()


class PlatformClient(APIClient):
    """Paystack calling the platform's webhook."""

    def request(self, **kwargs):
        with (
            use_platform_database(),
            TestCase.captureOnCommitCallbacks(using="default", execute=True),
        ):
            return super().request(**kwargs)


@pytest.fixture
def settled(admin):  # noqa: F811
    response = admin.put(f"{SETTINGS}/payments/", {**MOMO, "password": PASSWORD}, format="json")
    assert response.status_code == 200, response.json()
    return response.json()


@pytest.fixture
def family(member, sign_in, pupils):  # noqa: F811
    parent = member("parent", phone=MOTHER, email=None, name="Akosua Boateng")
    Guardian.objects.filter(pk=pupils["mother"].pk).update(account=parent)
    return sign_in(parent)


def _pay(client, invoice, amount="500.00", method="momo"):
    return client.post(
        f"{API}/invoices/{invoice.public_id}/pay-online/",
        {"amount": amount, "method": method},
        format="json",
    )


def _verify(client, reference):
    return client.post(f"{API}/online/{reference}/verify/")


# --- where the money goes ---------------------------------------------------------------------


def test_setting_up_where_payments_settle(admin, accountant):  # noqa: F811
    banks = admin.get(f"{SETTINGS}/payments/banks/", {"type": "mobile_money"}).json()["results"]
    assert {"code": "MTN", "name": "MTN Mobile Money"} in banks
    assert admin.get(f"{SETTINGS}/payments/banks/", {"type": "cash"}).status_code == 400

    assert accountant.put(f"{SETTINGS}/payments/", MOMO, format="json").status_code == 403
    wrong = admin.put(f"{SETTINGS}/payments/", {**MOMO, "password": "nope"}, format="json")
    assert wrong.status_code == 400 and "password" in wrong.json()
    bad_bank = admin.put(
        f"{SETTINGS}/payments/",
        {**MOMO, "bank_code": "040100", "password": PASSWORD},
        format="json",
    )
    assert "bank_code" in bad_bank.json()
    short = admin.put(
        f"{SETTINGS}/payments/",
        {**MOMO, "account_number": "02412", "password": PASSWORD},
        format="json",
    )
    assert "account_number" in short.json()

    saved = admin.put(f"{SETTINGS}/payments/", {**MOMO, "password": PASSWORD}, format="json")
    assert saved.status_code == 200, saved.json()
    body = saved.json()
    assert body["enabled"] is True
    assert body["settlement"]["bank_name"] == "MTN Mobile Money"
    assert body["settlement"]["account_number"] == "•••• 4567"
    [(code, made)] = FakeGateway.subaccounts.items()
    assert made["account_number"] == "0241234567"
    assert made["percentage_charge"] == 0
    assert AuditEvent.objects.filter(action="fees.online_payments_set_up").exists()

    card = admin.get(f"{SETTINGS}/").json()["payments"]
    assert card["available"] is True and card["enabled"] is True
    assert card["settlement"]["kind"] == "mobile_money"

    # Changing the account keeps the same subaccount.
    bank = {"kind": "ghipss", "bank_code": "040100", "account_number": "1441000123456"}
    admin.put(f"{SETTINGS}/payments/", {**bank, "password": PASSWORD}, format="json")
    assert list(FakeGateway.subaccounts) == [code]
    assert FakeGateway.subaccounts[code]["account_number"] == "1441000123456"

    off = admin.delete(f"{SETTINGS}/payments/")
    assert off.json()["enabled"] is False
    assert FakeGateway.subaccounts[code]["active"] is False


# --- a parent pays ----------------------------------------------------------------------------


def test_a_parent_pays_by_mobile_money(settled, family, billed, sms_outbox):  # noqa: F811
    efua = billed["Efua"]
    assert all(child["pay_online"] for child in family.get(f"{API}/children/").json())
    options = family.get(f"{API}/invoices/{efua.public_id}/pay-online/").json()
    assert options["available"] is True
    assert options["balance"] == "1450.00"
    assert options["choices"][0] == {
        "key": "balance",
        "label": "The full balance",
        "amount": "1450.00",
    }

    assert _pay(family, efua, "2000.00").status_code == 400  # more than the balance
    started = _pay(family, efua)
    assert started.status_code == 201, started.json()
    reference = started.json()["reference"]
    assert reference.startswith("KF-9001-")
    assert started.json()["authorization_url"].endswith(f"?checkout={reference}")
    sent = FakeGateway.started[reference]
    assert sent["amount"] == 50000
    assert sent["subaccount"].startswith("ACCT_fake") and sent["bearer"] == "subaccount"
    assert sent["channels"] == ["mobile_money"]

    waiting = _verify(family, reference).json()
    assert waiting["status"] == "pending" and waiting["payment"] is None

    FakeGateway.pay(reference, fees=975, bank="MTN")
    before = len(sms_outbox)
    done = _verify(family, reference).json()
    assert done["status"] == "paid"
    assert done["invoice"]["balance"] == "950.00"
    assert done["payment"]["receipt_number"].startswith("RC-")
    payment = Payment.objects.get(reference=reference)
    assert payment.online and payment.method == "momo" and payment.network == "mtn"
    assert payment.received_by is None
    assert OnlineCheckout.objects.get(reference=reference).provider_fee == 9.75
    assert [t.recipients for t in sms_outbox[before:]] == [[MOTHER]]  # the receipt
    assert AuditEvent.objects.get(action="fees.payment_online").actor_label == "Paystack"

    # Asking again changes nothing.
    assert _verify(family, reference).json()["status"] == "paid"
    assert Payment.objects.filter(reference=reference).count() == 1


def test_paystack_webhook_counts_a_fee_payment(settled, family, billed):  # noqa: F811
    reference = _pay(family, billed["Kofi"], "100.00", method="card").json()["reference"]
    FakeGateway.pay(reference, channel="card")
    raw = json.dumps({"event": "charge.success", "data": {"reference": reference}}).encode()
    signature = hmac.new(webhook_secret().encode(), raw, hashlib.sha512).hexdigest()
    answer = PlatformClient().post(
        "/api/v1/billing/paystack/webhook/",
        raw,
        content_type="application/json",
        HTTP_X_PAYSTACK_SIGNATURE=signature,
    )
    assert answer.status_code == 200
    checkout = OnlineCheckout.objects.get(reference=reference)
    assert checkout.status == "paid" and checkout.payment.method == "card"
    # Not ours at all: still 200, so Paystack stops retrying.
    other = json.dumps({"event": "charge.success", "data": {"reference": "KF-1-abc"}}).encode()
    signature = hmac.new(webhook_secret().encode(), other, hashlib.sha512).hexdigest()
    assert (
        PlatformClient()
        .post(
            "/api/v1/billing/paystack/webhook/",
            other,
            content_type="application/json",
            HTTP_X_PAYSTACK_SIGNATURE=signature,
        )
        .status_code
        == 200
    )


def test_money_that_cant_go_on_the_invoice(settled, family, billed, accountant, admin):  # noqa: F811
    efua = billed["Efua"]
    reference = _pay(family, efua, "1450.00").json()["reference"]
    # Meanwhile the office takes the whole balance in cash.
    _record(accountant, efua, "1450.00", method="cash", reference="")
    FakeGateway.pay(reference)
    result = _verify(family, reference).json()
    assert result["status"] == "attention"
    assert "balance" in result["message"]
    staff_view = accountant.get(f"{API}/invoices/{efua.public_id}/").json()
    assert staff_view["online_problems"][0]["reference"] == reference
    card = admin.get(f"{SETTINGS}/").json()["payments"]
    assert card["attention_count"] == 1
    assert AuditEvent.objects.filter(action="fees.online_payment_problem").exists()


def test_who_can_pay_online(admin, family, billed, accountant):  # noqa: F811
    kofi = billed["Kofi"]
    first = family.get(f"{API}/invoices/{kofi.public_id}/pay-online/").json()
    assert first["available"] is False
    assert "hasn’t set up" in first["reason"]
    assert _pay(family, kofi).status_code == 409

    admin.put(f"{SETTINGS}/payments/", {**MOMO, "password": PASSWORD}, format="json")
    staff = accountant.get(f"{API}/invoices/{kofi.public_id}/pay-online/").json()
    assert staff["available"] is False and "parents" in staff["reason"]
    assert _pay(accountant, kofi).status_code == 403
    # Another family's child isn't visible at all.
    assert _pay(family, billed["Yaw"]).status_code == 404


def test_the_hourly_job_checks_payments_nobody_came_back_from(settled, family, billed):  # noqa: F811
    reference = _pay(family, billed["Efua"], "300.00").json()["reference"]
    FakeGateway.pay(reference)
    OnlineCheckout.objects.filter(reference=reference).update(
        created_at=timezone.now() - timedelta(minutes=20)
    )
    assert check_online_payments() == 1
    assert OnlineCheckout.objects.get(reference=reference).status == "paid"

    stale = _pay(family, billed["Efua"], "200.00").json()["reference"]
    OnlineCheckout.objects.filter(reference=stale).update(
        created_at=timezone.now() - timedelta(hours=49)
    )
    check_online_payments()
    assert OnlineCheckout.objects.get(reference=stale).status == "abandoned"

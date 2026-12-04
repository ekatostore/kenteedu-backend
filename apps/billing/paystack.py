"""Paystack (https://paystack.com/docs/api/): schools pay KenteEdu by Mobile Money or card.

We use Paystack's own checkout (redirect or the Inline popup), so card numbers and Mobile
Money approvals never touch our servers:

  POST /transaction/initialize   {email, amount (pesewas, as a string), currency "GHS",
                                  reference, callback_url, channels, metadata (JSON string)}
                                 → data.authorization_url, data.access_code, data.reference
  GET  /transaction/verify/:ref  → data.status ("success", "failed", "abandoned", ...),
                                 data.amount (pesewas), currency, paid_at, channel, fees
  Webhook: POST with header x-paystack-signature = HMAC-SHA512(raw body, secret key).

A payment counts only after GET /transaction/verify says "success" for the amount and
currency we expect: the webhook (and the browser's return) only tell us to check.

Parents' fee payments (apps.fees.services.online) go through the same account, split to the
school's own subaccount, so the money settles to the school:

  GET  /bank?country=ghana&type=mobile_money|ghipss   → [{name, code, type, currency}]
  POST /subaccount  {business_name, settlement_bank (bank code), account_number,
                     percentage_charge, ...}           → data.subaccount_code, account_name
  PUT  /subaccount/:code                               (change the account, or active=false)
  POST /transaction/initialize + {subaccount, bearer: "subaccount"}
"""

import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass
from typing import Any

import requests
from django.conf import settings
from django.utils.dateparse import parse_datetime

DEFAULT_URL = "https://api.paystack.co"
CHANNELS = {"momo": ["mobile_money"], "card": ["card"]}


class GatewayError(Exception):
    def __init__(self, message: str, *, retryable: bool = True):
        super().__init__(message)
        self.retryable = retryable


@dataclass(frozen=True)
class Started:
    authorization_url: str
    access_code: str
    reference: str


@dataclass(frozen=True)
class Verification:
    reference: str
    status: str  # success, failed, abandoned, ongoing, pending, reversed...
    amount: int = 0  # pesewas
    currency: str = ""
    paid_at: Any = None  # datetime or None
    channel: str = ""  # mobile_money, card, ...
    fees: int | None = None  # pesewas
    gateway_response: str = ""
    bank: str = ""  # authorization.bank: the Mobile Money network ("MTN") or card issuer


@dataclass(frozen=True)
class Bank:
    name: str
    code: str
    kind: str  # mobile_money or ghipss (a bank)


@dataclass(frozen=True)
class Subaccount:
    code: str
    account_name: str
    bank_name: str


def signature_ok(secret: str, body: bytes, signature: str) -> bool:
    if not secret or not signature:
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha512).hexdigest()
    return hmac.compare_digest(expected, signature.strip())


def _verification(reference: str, data: dict) -> Verification:
    paid_at = data.get("paid_at") or data.get("paidAt")
    fees = data.get("fees")
    authorization = data.get("authorization") if isinstance(data.get("authorization"), dict) else {}
    return Verification(
        reference=str(data.get("reference") or reference),
        status=str(data.get("status") or "").lower(),
        amount=int(data.get("amount") or 0),
        currency=str(data.get("currency") or "").upper(),
        paid_at=parse_datetime(paid_at) if isinstance(paid_at, str) else None,
        channel=str(data.get("channel") or ""),
        fees=int(fees) if isinstance(fees, int | float) else None,
        gateway_response=str(data.get("gateway_response") or "")[:200],
        bank=str(authorization.get("bank") or "")[:60],
    )


def _subaccount(data: dict, fallback_bank: str = "") -> Subaccount:
    bank = data.get("settlement_bank") or data.get("bank") or fallback_bank
    if isinstance(bank, dict):
        bank = bank.get("name", "")
    code = str(data.get("subaccount_code") or "")
    if not code:
        raise GatewayError("Paystack didn't return a subaccount.", retryable=False)
    return Subaccount(
        code=code,
        account_name=str(data.get("account_name") or "")[:120],
        bank_name=str(bank or "")[:120],
    )


class PaystackClient:
    def __init__(
        self,
        *,
        secret_key: str,
        url: str = DEFAULT_URL,
        timeout: float = 20,
        session: requests.Session | None = None,
    ):
        if not secret_key:
            raise ValueError("A Paystack secret key is required.")
        self.secret_key = secret_key
        self.url = url.rstrip("/")
        self.timeout = timeout
        self.session = session or requests.Session()

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        try:
            response = self.session.request(
                method,
                f"{self.url}{path}",
                json=body,
                headers={"Authorization": f"Bearer {self.secret_key}"},
                timeout=self.timeout,
            )
        except requests.RequestException as error:
            raise GatewayError(f"Couldn't reach Paystack: {error.__class__.__name__}") from error
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        if response.status_code >= 500:
            raise GatewayError(f"Paystack answered {response.status_code}.")
        if response.status_code >= 400 or not payload.get("status"):
            message = str(payload.get("message") or f"Paystack answered {response.status_code}.")
            raise GatewayError(message[:200], retryable=response.status_code == 429)
        data = payload.get("data")
        return data if isinstance(data, dict) else {}

    def initialize(
        self,
        *,
        email: str,
        amount: int,
        reference: str,
        callback_url: str,
        channels: list[str],
        metadata: dict,
        subaccount: str = "",
        bearer: str = "",
    ) -> Started:
        body = {
            "email": email,
            "amount": str(amount),
            "currency": "GHS",
            "reference": reference,
            "callback_url": callback_url,
            "channels": channels,
            "metadata": json.dumps(metadata),
        }
        if subaccount:
            body["subaccount"] = subaccount
            if bearer:
                body["bearer"] = bearer
        data = self._call("POST", "/transaction/initialize", body)
        if not data.get("authorization_url"):
            raise GatewayError("Paystack didn't return a checkout link.")
        return Started(
            authorization_url=str(data["authorization_url"]),
            access_code=str(data.get("access_code") or ""),
            reference=str(data.get("reference") or reference),
        )

    def verify(self, reference: str) -> Verification:
        return _verification(reference, self._call("GET", f"/transaction/verify/{reference}"))

    def banks(self, kind: str) -> list[Bank]:
        """Ghana's banks (kind "ghipss") or Mobile Money networks ("mobile_money")."""
        try:
            response = self.session.get(
                f"{self.url}/bank",
                params={"country": "ghana", "type": kind, "perPage": 100},
                headers={"Authorization": f"Bearer {self.secret_key}"},
                timeout=self.timeout,
            )
            payload = response.json()
        except (requests.RequestException, ValueError) as error:
            raise GatewayError(f"Couldn't reach Paystack: {error.__class__.__name__}") from error
        rows = payload.get("data") if isinstance(payload, dict) else None
        if response.status_code >= 400 or not isinstance(rows, list):
            raise GatewayError(f"Paystack answered {response.status_code}.")
        return [
            Bank(name=str(row.get("name") or ""), code=str(row.get("code") or ""), kind=kind)
            for row in rows
            if isinstance(row, dict) and row.get("code") and row.get("active", True)
        ]

    def create_subaccount(
        self,
        *,
        business_name: str,
        bank_code: str,
        account_number: str,
        percentage_charge: float,
        email: str = "",
        metadata: dict | None = None,
    ) -> Subaccount:
        data = self._call(
            "POST",
            "/subaccount",
            {
                "business_name": business_name,
                "settlement_bank": bank_code,
                "bank_code": bank_code,
                "account_number": account_number,
                "percentage_charge": percentage_charge,
                "primary_contact_email": email,
                "metadata": json.dumps(metadata or {}),
            },
        )
        return _subaccount(data)

    def update_subaccount(
        self,
        code: str,
        *,
        business_name: str,
        bank_code: str = "",
        account_number: str = "",
        active: bool = True,
    ) -> Subaccount:
        body: dict = {"business_name": business_name, "active": active}
        if bank_code and account_number:
            body.update(
                {
                    "settlement_bank": bank_code,
                    "bank_code": bank_code,
                    "account_number": account_number,
                }
            )
        return _subaccount(self._call("PUT", f"/subaccount/{code}", body))


FAKE_BANKS = [
    Bank("MTN Mobile Money", "MTN", "mobile_money"),
    Bank("Telecel Cash", "VOD", "mobile_money"),
    Bank("AirtelTigo Money", "ATL", "mobile_money"),
    Bank("GCB Bank", "040100", "ghipss"),
    Bank("Ecobank Ghana", "130100", "ghipss"),
    Bank("Fidelity Bank Ghana", "240100", "ghipss"),
]


class FakeGateway:
    """For tests and local development: nothing leaves the machine.

    Tests call FakeGateway.pay(reference, amount) to play the payer. With
    PAYMENTS_FAKE_AUTOPAY (local development), every checkout succeeds when it's checked.
    """

    started: dict[str, dict] = {}
    results: dict[str, Verification] = {}
    subaccounts: dict[str, dict] = {}

    @classmethod
    def reset(cls) -> None:
        cls.started.clear()
        cls.results.clear()
        cls.subaccounts.clear()

    @classmethod
    def pay(
        cls,
        reference: str,
        amount: int | None = None,
        *,
        channel: str = "mobile_money",
        status: str = "success",
        currency: str = "GHS",
        fees: int = 0,
        bank: str = "MTN",
    ) -> None:
        from django.utils import timezone

        expected = cls.started.get(reference, {}).get("amount", 0)
        cls.results[reference] = Verification(
            reference=reference,
            status=status,
            amount=expected if amount is None else amount,
            currency=currency,
            paid_at=timezone.now() if status == "success" else None,
            channel=channel,
            fees=fees,
            gateway_response="Approved" if status == "success" else "Declined",
            bank=bank if channel == "mobile_money" else "",
        )

    def initialize(
        self,
        *,
        email,
        amount,
        reference,
        callback_url,
        channels,
        metadata,
        subaccount="",
        bearer="",
    ) -> Started:
        type(self).started[reference] = {
            "email": email,
            "amount": amount,
            "channels": channels,
            "metadata": metadata,
            "callback_url": callback_url,
            "subaccount": subaccount,
            "bearer": bearer,
        }
        code = secrets.token_hex(6)
        # Locally the "checkout" sends the browser straight back.
        return Started(authorization_url=callback_url, access_code=code, reference=reference)

    def verify(self, reference: str) -> Verification:
        if reference in type(self).results:
            return type(self).results[reference]
        if getattr(settings, "PAYMENTS_FAKE_AUTOPAY", False) and reference in type(self).started:
            type(self).pay(reference)
            return type(self).results[reference]
        if reference not in type(self).started:
            raise GatewayError("Transaction reference not found.", retryable=False)
        return Verification(reference=reference, status="ongoing")

    def banks(self, kind: str) -> list[Bank]:
        return [bank for bank in FAKE_BANKS if bank.kind == kind]

    def create_subaccount(
        self,
        *,
        business_name,
        bank_code,
        account_number,
        percentage_charge,
        email="",
        metadata=None,
    ) -> Subaccount:
        bank = next((b for b in FAKE_BANKS if b.code == bank_code), None)
        if bank is None or not account_number.isdigit() or len(account_number) < 9:
            raise GatewayError("Account number is invalid.", retryable=False)
        code = f"ACCT_fake{secrets.token_hex(5)}"
        type(self).subaccounts[code] = {
            "business_name": business_name,
            "bank_code": bank_code,
            "account_number": account_number,
            "percentage_charge": percentage_charge,
            "active": True,
        }
        return Subaccount(code=code, account_name=business_name.upper(), bank_name=bank.name)

    def update_subaccount(
        self, code, *, business_name, bank_code="", account_number="", active=True
    ) -> Subaccount:
        # Forgotten when the server restarts (locally): start the record again.
        found = type(self).subaccounts.setdefault(
            code, {"bank_code": bank_code, "account_number": account_number, "active": True}
        )
        if bank_code and account_number:
            if not any(b.code == bank_code for b in FAKE_BANKS) or not account_number.isdigit():
                raise GatewayError("Account number is invalid.", retryable=False)
            found.update(bank_code=bank_code, account_number=account_number)
        found.update(business_name=business_name, active=active)
        bank = next((b for b in FAKE_BANKS if b.code == found["bank_code"]), None)
        return Subaccount(
            code=code, account_name=business_name.upper(), bank_name=bank.name if bank else ""
        )


def gateway():
    """The configured gateway, or None when online payments aren't set up."""
    name = getattr(settings, "PAYMENTS_GATEWAY", "")
    if name == "fake":
        return FakeGateway()
    if name == "paystack" and settings.PAYSTACK_SECRET_KEY:
        return PaystackClient(
            secret_key=settings.PAYSTACK_SECRET_KEY,
            url=settings.PAYSTACK_API_URL,
            timeout=settings.PAYSTACK_TIMEOUT_SECONDS,
        )
    return None


def webhook_secret() -> str:
    """Paystack signs webhooks with the secret key itself."""
    if getattr(settings, "PAYMENTS_GATEWAY", "") == "fake":
        return settings.PAYSTACK_SECRET_KEY or "fake-paystack-secret"
    return settings.PAYSTACK_SECRET_KEY

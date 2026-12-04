"""Arkesel SMS (https://sms.arkesel.com/api/v2/sms/send). Used for single and bulk SMS.

Request:  POST, header "api-key", JSON {"sender", "message", "recipients": ["233..."]}
Success:  HTTP 200 with {"status": "success", "data": ...}
Errors:   401 bad key, 402 not enough credit, 403 not allowed, 422 invalid request, 5xx.

ArkeselClient is plain Python (easy to test). ArkeselSmsBackend reads Django settings.
"""

from collections.abc import Iterator
from typing import Any

import requests

from .base import BaseSmsBackend, SmsError, SmsResult

DEFAULT_URL = "https://sms.arkesel.com/api/v2/sms/send"
BALANCE_PATH = "/api/v2/clients/balance-details"  # GET, same api-key header
# Numbers per request. Conservative: larger lists are split into several requests.
MAX_RECIPIENTS_PER_REQUEST = 100

_NOT_RETRYABLE = {
    400: "Arkesel rejected the request",
    401: "Arkesel rejected the API key",
    402: "The Arkesel account doesn't have enough SMS credit",
    403: "Arkesel refused this request (check the sender ID is approved)",
    422: "Arkesel couldn't accept the message or numbers",
}


def to_arkesel_number(e164: str) -> str:
    """'+233248135520' → '233248135520' (international format without the plus)."""
    return e164.removeprefix("+")


def _chunks(items: list[str], size: int) -> Iterator[list[str]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


def _message_ids(data: Any) -> list[str]:
    """Pull message ids out of Arkesel's 'data' (a list of objects or one object)."""
    entries = data if isinstance(data, list) else [data] if isinstance(data, dict) else []
    ids = []
    for entry in entries:
        if isinstance(entry, dict) and entry.get("id") is not None:
            ids.append(str(entry["id"]))
    return ids


class ArkeselClient:
    def __init__(
        self,
        *,
        api_key: str,
        url: str = DEFAULT_URL,
        timeout: float = 15,
        session: requests.Session | None = None,
    ):
        if not api_key:
            raise ValueError("An Arkesel API key is required.")
        self.api_key = api_key
        self.url = url
        self.timeout = timeout
        self.session = session or requests.Session()

    def send(self, *, sender: str, message: str, recipients: list[str]) -> list[str]:
        if not sender:
            raise SmsError("No Arkesel sender ID is set.", retryable=False)
        if not 1 <= len(sender) <= 11:
            raise SmsError("Arkesel sender IDs are 1 to 11 characters.", retryable=False)
        numbers = [to_arkesel_number(number) for number in recipients]
        ids: list[str] = []
        for batch in _chunks(numbers, MAX_RECIPIENTS_PER_REQUEST):
            ids.extend(self._send_batch(sender=sender, message=message, recipients=batch))
        return ids

    def _send_batch(self, *, sender: str, message: str, recipients: list[str]) -> list[str]:
        try:
            response = self.session.post(
                self.url,
                json={"sender": sender, "message": message, "recipients": recipients},
                headers={"api-key": self.api_key, "Accept": "application/json"},
                timeout=self.timeout,
            )
        except requests.RequestException as error:
            raise SmsError(f"Couldn't reach Arkesel: {error}", retryable=True) from error

        try:
            body = response.json()
        except ValueError:
            body = None

        status = response.status_code
        if status in _NOT_RETRYABLE:
            detail = body.get("message") if isinstance(body, dict) else None
            raise SmsError(
                f"{_NOT_RETRYABLE[status]} ({status}){f': {detail}' if detail else ''}",
                retryable=False,
                status_code=status,
            )
        if status >= 500 or status == 429:
            raise SmsError(f"Arkesel is unavailable ({status})", retryable=True, status_code=status)
        if not 200 <= status < 300 or not isinstance(body, dict):
            raise SmsError(
                f"Unexpected Arkesel response ({status})", retryable=True, status_code=status
            )
        if str(body.get("status", "")).lower() != "success":
            raise SmsError(
                f"Arkesel didn't accept the message: {body.get('message') or body.get('status')}",
                retryable=False,
                status_code=status,
            )
        return _message_ids(body.get("data"))

    def balance(self) -> int | None:
        try:
            response = self.session.get(
                balance_url(self.url),
                headers={"api-key": self.api_key, "Accept": "application/json"},
                timeout=self.timeout,
            )
            if response.status_code != 200:
                return None
            return _balance_from(response.json())
        except (requests.RequestException, ValueError):
            return None


def _balance_from(body) -> int | None:
    """Arkesel's balance details: {"status": "success", "data": {"sms_balance": …}}. The
    field is read defensively (several names have been seen); anything else is "unknown"."""
    if not isinstance(body, dict):
        return None
    data = body.get("data", body)
    if not isinstance(data, dict):
        return None
    for name in ("sms_balance", "balance", "sms_credit", "credit"):
        value = data.get(name)
        try:
            return int(float(str(value).replace(",", "")))
        except (TypeError, ValueError):
            continue
    return None


def balance_url(send_url: str) -> str:
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(send_url)
    return urlunsplit((parts.scheme, parts.netloc, BALANCE_PATH, "", ""))


class ArkeselSmsBackend(BaseSmsBackend):
    provider = "arkesel"

    def __init__(self) -> None:
        from django.conf import settings

        self.client = ArkeselClient(
            api_key=settings.ARKESEL_API_KEY,
            url=settings.ARKESEL_SMS_URL,
            timeout=settings.ARKESEL_TIMEOUT_SECONDS,
        )

    def send(self, *, recipients: list[str], message: str, sender: str) -> SmsResult:
        ids = self.client.send(sender=sender, message=message, recipients=recipients)
        return SmsResult(provider=self.provider, message_ids=ids)

    def balance(self) -> int | None:
        return self.client.balance()

"""Tests: keep sent SMS in a list, like Django's locmem email backend (mail.outbox)."""

from dataclasses import dataclass

from .base import BaseSmsBackend, SmsResult


@dataclass(frozen=True)
class SentSms:
    recipients: list[str]
    message: str
    sender: str


outbox: list[SentSms] = []
CREDITS = 5000  # what balance() reports in tests


class MemorySmsBackend(BaseSmsBackend):
    provider = "memory"

    def send(self, *, recipients: list[str], message: str, sender: str) -> SmsResult:
        outbox.append(SentSms(recipients=list(recipients), message=message, sender=sender))
        return SmsResult(provider=self.provider, message_ids=[f"mem-{len(outbox)}"])

    def balance(self) -> int | None:
        return CREDITS

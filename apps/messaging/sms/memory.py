from dataclasses import dataclass

from .base import BaseSmsBackend, SmsError, SmsResult


@dataclass(frozen=True)
class SentSms:
    recipients: list[str]
    message: str
    sender: str


outbox: list[SentSms] = []
CREDITS = 5000
refused_senders: set[str] = set()


class MemorySmsBackend(BaseSmsBackend):
    provider = "memory"

    def send(self, *, recipients: list[str], message: str, sender: str) -> SmsResult:
        if sender in refused_senders:
            raise SmsError(
                f"Arkesel refused this request (check the sender ID is approved) (403): {sender}",
                retryable=False,
                status_code=403,
            )
        outbox.append(SentSms(recipients=list(recipients), message=message, sender=sender))
        return SmsResult(provider=self.provider, message_ids=[f"mem-{len(outbox)}"])

    def balance(self) -> int | None:
        return CREDITS

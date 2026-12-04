"""The interface every SMS backend implements, and the error they raise."""

from dataclasses import dataclass, field

from ..errors import SendError


class SmsError(SendError):
    """Sending an SMS failed."""


@dataclass(frozen=True)
class SmsResult:
    provider: str
    message_ids: list[str] = field(default_factory=list)


class BaseSmsBackend:
    provider = "base"

    def send(self, *, recipients: list[str], message: str, sender: str) -> SmsResult:
        """Send one message to one or more numbers in E.164 (+233...)."""
        raise NotImplementedError

    def balance(self) -> int | None:
        """SMS credits left on the account, or None when it can't be known."""
        return None

from dataclasses import dataclass, field

from ..errors import SendError


class SmsError(SendError):
    pass


@dataclass(frozen=True)
class SmsResult:
    provider: str
    message_ids: list[str] = field(default_factory=list)


class BaseSmsBackend:
    provider = "base"

    def send(self, *, recipients: list[str], message: str, sender: str) -> SmsResult:
        raise NotImplementedError

    def balance(self) -> int | None:
        return None

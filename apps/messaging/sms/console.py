"""Development: print SMS to the terminal instead of sending them."""

import logging

from .base import BaseSmsBackend, SmsResult

logger = logging.getLogger("sms")


class ConsoleSmsBackend(BaseSmsBackend):
    provider = "console"

    def send(self, *, recipients: list[str], message: str, sender: str) -> SmsResult:
        logger.info(
            "\n----- SMS (not sent: console backend) -----\nFrom: %s\nTo: %s\n\n%s\n%s",
            sender or "(no sender ID)",
            ", ".join(recipients),
            message,
            "-" * 44,
        )
        return SmsResult(provider=self.provider, message_ids=[])

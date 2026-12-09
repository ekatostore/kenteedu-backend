import hmac
from dataclasses import dataclass
from datetime import timedelta

from django.db.models import F
from django.utils import timezone

from apps.core.ghana import mask_ghana_phone

from ..models import OneTimeCode
from .common import code_hash, cooldown, new_code, queue_sms, rate_limit, retry_error

CODE_MINUTES = 5
RESEND_SECONDS = 30
PER_HOUR = 5
MAX_ATTEMPTS = 5

_TEXTS = {
    OneTimeCode.Purpose.SIGN_IN: "{school}: your sign-in code is {code}. It expires in "
    "{minutes} minutes. Never share it.",
    OneTimeCode.Purpose.TWO_STEP: "{school}: your verification code is {code}. It expires in "
    "{minutes} minutes. Never share it.",
    OneTimeCode.Purpose.PASSWORD_RESET: "{school}: your password reset code is {code}. It "
    "expires in {minutes} minutes. If you didn't ask for it, ignore this message.",
    OneTimeCode.Purpose.VERIFY_PHONE: "{school}: your code to turn on two-step verification "
    "is {code}. It expires in {minutes} minutes.",
}


@dataclass(frozen=True)
class CodeSent:
    sent_to: str
    expires_in_seconds: int = CODE_MINUTES * 60
    resend_after_seconds: int = RESEND_SECONDS

    def as_dict(self) -> dict:
        return {
            "sent_to": self.sent_to,
            "expires_in_seconds": self.expires_in_seconds,
            "resend_after_seconds": self.resend_after_seconds,
        }


def check_limits(purpose: str, phone: str) -> None:
    wait = cooldown(f"code:{purpose}:{phone}", RESEND_SECONDS)
    if wait:
        raise retry_error(wait, f"Wait {wait} seconds before asking for another code.")
    wait = rate_limit(f"codes:{phone}", limit=PER_HOUR, window_seconds=3600)
    if wait:
        raise retry_error(wait, "Too many codes for this number. Try again in an hour.")


def issue(school, user, purpose: str, *, phone: str | None = None) -> CodeSent:
    phone = phone or user.phone
    now = timezone.now()
    OneTimeCode.objects.filter(user=user, purpose=purpose, used_at__isnull=True).update(used_at=now)
    code = new_code()
    record = OneTimeCode.objects.create(
        user=user,
        purpose=purpose,
        phone=phone,
        code_hash=code_hash(code, purpose=purpose, user_id=user.pk),
        expires_at=now + timedelta(minutes=CODE_MINUTES),
    )
    message = _TEXTS[purpose].format(school=school.name, code=code, minutes=CODE_MINUTES)
    queue_sms(
        school, to=phone, message=message, purpose=f"access.{purpose}", key=f"code:{record.pk}"
    )
    return CodeSent(sent_to=mask_ghana_phone(phone))


def masked(phone: str) -> CodeSent:
    return CodeSent(sent_to=mask_ghana_phone(phone))


def verify(user, purpose: str, code: str) -> bool:
    now = timezone.now()
    record = (
        OneTimeCode.objects.filter(
            user=user, purpose=purpose, used_at__isnull=True, expires_at__gt=now
        )
        .order_by("-created_at")
        .first()
    )
    if record is None or record.attempts >= MAX_ATTEMPTS:
        return False
    expected = code_hash(code.strip(), purpose=purpose, user_id=user.pk)
    if not hmac.compare_digest(record.code_hash, expected):
        OneTimeCode.objects.filter(pk=record.pk).update(attempts=F("attempts") + 1)
        return False
    return bool(OneTimeCode.objects.filter(pk=record.pk, used_at__isnull=True).update(used_at=now))

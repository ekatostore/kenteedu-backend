from datetime import date
from email.utils import parseaddr

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from apps.audit.services import record_event
from apps.core.errors import ApiError
from apps.core.ghana import to_e164_ghana_phone
from apps.fees.services import online
from apps.messaging.services import email_backend_name
from apps.tenancy import sender_ids
from apps.tenancy.context import on_commit

TEST_COOLDOWN = 60


def _sms_live() -> bool:
    return settings.SMS_BACKEND.endswith("ArkeselSmsBackend") and bool(settings.ARKESEL_API_KEY)


def _email_live() -> bool:
    return email_backend_name() == "resend" and bool(settings.ANYMAIL.get("RESEND_API_KEY"))


def _allowance(school) -> dict | None:
    from apps.billing.services import school as billing
    from apps.tenancy.models import School

    record = School.objects.filter(pk=school.pk).first()
    subscription = billing._subscription(record) if record else None
    return billing._sms(subscription) if subscription else None


def _sent_this_month(school) -> int:
    from apps.billing.school_data import sms_used

    today = timezone.localdate()
    return sms_used(school, since=date(today.year, today.month, 1), until=today)


def status(school, account) -> dict:
    from apps.school.services.profile import profile

    name, address = parseaddr(settings.DEFAULT_FROM_EMAIL)
    record = profile(school)
    return {
        "sms": {
            "provider": "Arkesel",
            "connected": _sms_live(),
            "sender_id": sender_ids.sender_for(school.pk) or sender_ids.platform_sender(),
            "credits": _allowance(school),
            "sent_this_month": _sent_this_month(school),
            "test_phone": account.user.phone or "",
        },
        "email": {
            "provider": "Resend",
            "connected": _email_live(),
            "from_name": name or settings.PRODUCT_NAME,
            "from_address": address,
            "reply_to": record.email,
        },
        "payments": online.status(school),
        "sign_in": [
            {"key": "google", "name": "Google Workspace", "available": False},
            {"key": "microsoft", "name": "Microsoft 365", "available": False},
        ],
    }


def send_test_sms(school, account, phone: str = "", *, request=None) -> str:
    from apps.access.tasks import send_school_sms

    number = to_e164_ghana_phone(phone) if phone else account.user.phone
    if phone and not number:
        raise ApiError(
            "Enter a Ghana mobile number.",
            code="invalid",
            extra={"phone": ["Enter a Ghana mobile number."]},
        )
    if not number:
        raise ApiError(
            "Add a phone number to your profile, or enter one.",
            code="invalid",
            extra={"phone": ["Enter a phone number."]},
        )
    key = f"integrations:test-sms:{school.pk}:{account.pk}"
    if not cache.add(key, 1, TEST_COOLDOWN):
        raise ApiError(
            "You sent a test a moment ago. Wait a minute before sending another.",
            code="too_soon",
            status=429,
        )
    from apps.school.services.profile import profile

    message = (
        f"Test message from {profile(school).name} on {settings.PRODUCT_NAME}. "
        "Your SMS sender is working."
    )
    stamp = timezone.now().strftime("%Y%m%d%H%M%S")
    on_commit(
        lambda: send_school_sms.delay(
            school.pk,
            [number],
            message,
            "integrations.test_sms",
            f"integrations.test_sms:{account.pk}:{stamp}",
            False,
        )
    )
    record_event(
        "integrations.test_sms_sent",
        actor=account.user,
        summary=f"Test SMS to {number}",
        request=request,
    )
    return number

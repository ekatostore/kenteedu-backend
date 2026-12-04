"""Small helpers every access service uses."""

import hashlib
import hmac
import math
import secrets

from django.conf import settings
from django.core.cache import cache

from apps.core.errors import ApiError
from apps.tenancy.context import database_alias, on_commit


def http(request):
    """The Django HttpRequest behind a DRF Request (login() and logout() need it)."""
    return getattr(request, "_request", request)


def school_of(request):
    """The school the request is for (apps.tenancy.middleware.SchoolRoute)."""
    school = getattr(http(request), "school", None)
    if school is None:
        raise ApiError("This only works on a school's address.", code="not_a_school", status=404)
    return school


class TooManyAttempts(ApiError):
    status_code = 429
    default_code = "too_many_attempts"
    default_detail = "Too many attempts. Wait a few minutes and try again."


def retry_error(seconds: int, detail: str | None = None) -> TooManyAttempts:
    minutes = max(1, math.ceil(seconds / 60))
    text = detail or (
        f"Too many attempts. Wait {minutes} minute{'s' if minutes != 1 else ''} and try again."
    )
    return TooManyAttempts(text, extra={"retry_after_seconds": max(1, int(seconds))})


def rate_limit(name: str, *, limit: int, window_seconds: int) -> int | None:
    """Count one more use of `name` in a fixed window. Returns the seconds to wait if the
    limit is passed, otherwise None. Keys are per school database."""
    key = f"access:{database_alias()}:{name}"
    if cache.add(key, 1, window_seconds):
        return None
    try:
        count = cache.incr(key)
    except ValueError:  # expired between add() and incr()
        cache.add(key, 1, window_seconds)
        return None
    return window_seconds if count > limit else None


def cooldown(name: str, seconds: int) -> int | None:
    """None the first time in `seconds`; afterwards the seconds still to wait (roughly)."""
    key = f"access:{database_alias()}:cooldown:{name}"
    if cache.add(key, 1, seconds):
        return None
    return seconds


def new_code() -> str:
    return f"{secrets.randbelow(10**6):06d}"


def code_hash(code: str, *, purpose: str, user_id: int) -> str:
    """HMAC, so a leaked table can't be brute-forced offline in a millisecond."""
    message = f"{purpose}:{user_id}:{code}".encode()
    return hmac.new(settings.SECRET_KEY.encode(), message, hashlib.sha256).hexdigest()


def queue_sms(school, *, to: str, message: str, purpose: str, key: str) -> None:
    """Every sign-in SMS carries a code or a one-time link, so the log never keeps the text."""
    from ..tasks import send_school_sms

    on_commit(lambda: send_school_sms.delay(school.pk, [to], message, purpose, key, True))


def queue_email(
    school,
    *,
    to: str,
    template: str,
    context: dict,
    purpose: str,
    key: str,
    redact_body: bool = False,
) -> None:
    from ..tasks import send_school_email

    on_commit(
        lambda: send_school_email.delay(
            school.pk, [to], template, context, purpose, key, redact_body
        )
    )


def school_context(school) -> dict:
    """What every school email template can use (plain values: jobs get JSON)."""
    return {"school_name": school.name, "school_address": school.address}


def school_url(school, path: str) -> str:
    return settings.SCHOOL_URL_TEMPLATE.format(slug=school.slug) + path

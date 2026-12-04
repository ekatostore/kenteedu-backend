"""Signing staff in and out of the console."""

import math
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import authenticate, login, logout
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from apps.audit.services import record_event
from apps.core.errors import ApiError

from .. import totp
from ..authentication import SESSION_VERSION_KEY
from ..models import LOCKOUT_MINUTES, PlatformSettings, StaffAccount

INVALID_MESSAGE = "The email, password or authenticator code isn’t right."


class InvalidCredentials(ApiError):
    status_code = 400
    default_code = "invalid_credentials"
    default_detail = INVALID_MESSAGE


class AccountLocked(ApiError):
    status_code = 403
    default_code = "account_locked"


def _http(request):
    """The Django HttpRequest behind a DRF Request (login() and logout() need it)."""
    return getattr(request, "_request", request)


def _locked_error(account: StaffAccount, now) -> AccountLocked:
    seconds = max(1, math.ceil((account.locked_until - now).total_seconds()))
    minutes = math.ceil(seconds / 60)
    return AccountLocked(
        f"Too many failed attempts. Try again in {minutes} minute{'s' if minutes != 1 else ''}.",
        extra={"retry_after_seconds": seconds},
    )


def _record_failure(account: StaffAccount | None, email: str, request, now) -> None:
    if account is None:
        record_event(
            "staff.sign_in_failed",
            actor_label=email[:150],
            summary="Unknown email address",
            request=request,
        )
        return
    threshold = PlatformSettings.load().lockout_threshold
    with transaction.atomic():
        locked = StaffAccount.objects.select_for_update().get(pk=account.pk)
        locked.failed_sign_ins += 1
        just_locked = locked.failed_sign_ins >= threshold
        if just_locked:
            locked.locked_until = now + timedelta(minutes=LOCKOUT_MINUTES)
            locked.failed_sign_ins = 0
        locked.save(update_fields=["failed_sign_ins", "locked_until", "updated_at"])
    record_event(
        "staff.sign_in_failed",
        actor=account.user,
        target=account,
        summary="Wrong password or authenticator code",
        request=request,
    )
    if just_locked:
        record_event(
            "staff.locked_out",
            actor=account.user,
            target=account,
            summary=f"Locked for {LOCKOUT_MINUTES} minutes after {threshold} failed sign-ins",
            request=request,
        )
        raise _locked_error(locked, now)


def start_session(request, account: StaffAccount) -> None:
    http_request = _http(request)
    login(http_request, account.user, backend="django.contrib.auth.backends.ModelBackend")
    http_request.session.set_expiry(settings.CONSOLE_SESSION_HOURS * 3600)
    http_request.session[SESSION_VERSION_KEY] = account.credentials_version


def sign_in(request, *, email: str, password: str, code: str) -> StaffAccount:
    """Password and authenticator code together (screen 01). Raises InvalidCredentials or
    AccountLocked; never says which part was wrong."""
    now = timezone.now()
    email = email.strip().lower()
    account = StaffAccount.objects.select_related("user").filter(user__email__iexact=email).first()
    if account is not None and account.is_locked(now):
        raise _locked_error(account, now)

    # authenticate() runs the password hasher even for unknown emails (no timing leak).
    user = authenticate(_http(request), email=email, password=password)
    step = None
    if (
        user is not None
        and account is not None
        and account.user_id == user.pk
        and account.can_sign_in
    ):
        step = totp.verify(account.totp_secret, code, last_used_step=account.totp_last_step)

    if step is None:
        _record_failure(account, email, request, now)
        raise InvalidCredentials()

    # A code is accepted once: store its step atomically, so two parallel sign-ins with the
    # same code can't both succeed.
    updated = (
        StaffAccount.objects.filter(pk=account.pk)
        .exclude(totp_last_step__gte=step)
        .update(
            totp_last_step=step,
            failed_sign_ins=0,
            locked_until=None,
            last_seen_at=now,
            updated_at=now,
        )
    )
    if not updated:
        _record_failure(account, email, request, now)
        raise InvalidCredentials()
    account.refresh_from_db()

    start_session(request, account)
    record_event("staff.signed_in", actor=account.user, target=account, request=request)
    return account


def sign_out(request, account: StaffAccount | None) -> None:
    if account is not None:
        record_event("staff.signed_out", actor=account.user, target=account, request=request)
    logout(_http(request))


def end_all_sessions(account: StaffAccount) -> None:
    """Every session for this person stops working on its next request."""
    StaffAccount.objects.filter(pk=account.pk).update(
        credentials_version=F("credentials_version") + 1
    )
    account.refresh_from_db(fields=["credentials_version"])

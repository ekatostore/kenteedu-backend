"""Signing in to a school (screens 02 and 12).

- Password: email or phone number + password, then a two-step code if the account uses
  one (SMS or authenticator app), unless this browser is trusted for 30 days.
- One-time SMS code: phone number + 6-digit code. Not for accounts with two-step
  verification on: they sign in with their password.

Wrong details always get the same answer, so nobody can find out who has an account.
After 5 failures for the same email or phone number, it's locked for 15 minutes.
"""

from dataclasses import dataclass, field
from datetime import timedelta

from django.contrib.auth.hashers import make_password
from django.utils import timezone

from apps.audit.services import record_event
from apps.console import totp
from apps.core.errors import ApiError
from apps.core.identifiers import Identifier, parse_identifier
from apps.tenancy.context import atomic

from ..models import LOCKOUT_MINUTES, LOCKOUT_THRESHOLD, OneTimeCode, SchoolAccount
from . import codes, sessions
from .common import TooManyAttempts, http, school_of

PENDING_KEY = "school_two_step_pending"
PENDING_MINUTES = 10
PENDING_ATTEMPTS = 5


class InvalidCredentials(ApiError):
    status_code = 401
    default_code = "invalid_credentials"
    default_detail = "The email, phone number or password is incorrect."


class InvalidCode(ApiError):
    status_code = 400
    default_code = "invalid_code"
    default_detail = "That code isn’t right or has expired. Check the SMS, or send a new code."


@dataclass
class Outcome:
    """What the sign-in form shows next."""

    status: str  # "signed_in" or "two_step_required"
    account: SchoolAccount | None = None
    challenge: dict = field(default_factory=dict)
    trusted_cookie: str | None = None


def _locked() -> TooManyAttempts:
    return TooManyAttempts(
        f"Too many attempts. Wait {LOCKOUT_MINUTES} minutes, or reset your password.",
        extra={"retry_after_seconds": LOCKOUT_MINUTES * 60},
    )


def find_account(identifier: Identifier) -> SchoolAccount | None:
    accounts = SchoolAccount.objects.select_related("user", "role")
    if identifier.kind == "email":
        return accounts.filter(user__email__iexact=identifier.value).first()
    return accounts.filter(user__phone=identifier.value).first()


def _fail_key(identifier: Identifier) -> str:
    return f"signin-failures:{identifier.value}"


def _failures_exceeded(identifier: Identifier) -> bool:
    from django.core.cache import cache

    from apps.tenancy.context import database_alias

    count = cache.get(f"access:{database_alias()}:{_fail_key(identifier)}") or 0
    return count >= LOCKOUT_THRESHOLD


def _record_failure(identifier: Identifier, account: SchoolAccount | None, request) -> None:
    from .common import rate_limit

    rate_limit(_fail_key(identifier), limit=LOCKOUT_THRESHOLD, window_seconds=LOCKOUT_MINUTES * 60)
    if account is None:
        record_event(
            "access.sign_in_failed",
            actor_label=identifier.value[:150],
            summary="No account with that email or phone",
            request=http(request),
        )
        return
    now = timezone.now()
    with atomic():
        locked = SchoolAccount.objects.select_for_update().get(pk=account.pk)
        locked.failed_sign_ins += 1
        just_locked = locked.failed_sign_ins >= LOCKOUT_THRESHOLD
        if just_locked:
            locked.locked_until = now + timedelta(minutes=LOCKOUT_MINUTES)
            locked.failed_sign_ins = 0
        locked.save(update_fields=["failed_sign_ins", "locked_until", "updated_at"])
    record_event(
        "access.locked_out" if just_locked else "access.sign_in_failed",
        actor=account.user,
        target=account,
        summary=f"Locked for {LOCKOUT_MINUTES} minutes after {LOCKOUT_THRESHOLD} failed sign-ins"
        if just_locked
        else "Wrong password",
        request=http(request),
    )


def _blocked(account: SchoolAccount) -> None:
    """Only said once the password was right, so it gives nothing away."""
    if account.status == SchoolAccount.Status.SUSPENDED:
        raise ApiError(
            "Your account is suspended. Contact your school office.",
            code="account_suspended",
            status=403,
        )


# --- password ---------------------------------------------------------------------------------


def with_password(request, *, identifier: str, password: str, remember: bool) -> Outcome:
    parsed = parse_identifier(identifier)
    if parsed is None:
        raise InvalidCredentials()
    if _failures_exceeded(parsed):
        raise _locked()
    account = find_account(parsed)
    if account is not None and account.is_locked:
        raise _locked()

    if account is None or not account.user.has_usable_password():
        make_password(password)  # same work as a real check: no timing difference
        ok = False
    else:
        ok = account.user.check_password(password)
    if not ok or account is None or account.is_deleted or not account.user.is_active:
        _record_failure(parsed, account, request)
        raise InvalidCredentials()
    _blocked(account)
    if account.status != SchoolAccount.Status.ACTIVE:
        raise InvalidCredentials()

    if needs_two_step(account) and not sessions.is_trusted(request, account):
        return _challenge(request, account, remember=remember, via="password")
    sessions.start(request, account, method="password", remember=remember)
    return Outcome("signed_in", account=account)


def needs_two_step(account: SchoolAccount) -> bool:
    if account.two_step_on:
        return True
    # Required but not set up yet: use SMS when there's a phone. Without one, they sign in
    # and are asked to set up an authenticator app first (me → two_step.setup_required).
    return account.two_step_enforced and bool(account.user.phone)


def _method_for(account: SchoolAccount) -> str:
    if (
        account.two_step_method == SchoolAccount.TwoStep.AUTHENTICATOR
        and account.authenticator_ready
    ):
        return "totp"
    return "sms"


def _challenge(request, account: SchoolAccount, *, remember: bool, via: str) -> Outcome:
    method = _method_for(account)
    http(request).session[PENDING_KEY] = {
        "user": account.user_id,
        "version": account.credentials_version,
        "remember": remember,
        "via": via,
        "until": (timezone.now() + timedelta(minutes=PENDING_MINUTES)).timestamp(),
        "attempts": 0,
    }
    challenge = {"method": method, "alternatives": _alternatives(account, method)}
    if method == "sms":
        challenge.update(_send_two_step_code(request, account, first=True).as_dict())
    return Outcome("two_step_required", account=account, challenge=challenge)


def _alternatives(account: SchoolAccount, method: str) -> list[str]:
    other = []
    if method != "totp" and account.authenticator_ready:
        other.append("totp")
    if method != "sms" and account.user.phone:
        other.append("sms")
    return other


def _send_two_step_code(request, account: SchoolAccount, *, first: bool = False) -> codes.CodeSent:
    try:
        codes.check_limits(OneTimeCode.Purpose.TWO_STEP, account.user.phone)
    except TooManyAttempts as error:
        wait = error.extra.get("retry_after_seconds", 0)
        if first and wait <= codes.RESEND_SECONDS:
            # Signed in again within 30 seconds: the code already sent still works.
            return codes.CodeSent(
                sent_to=codes.masked(account.user.phone).sent_to, resend_after_seconds=wait
            )
        raise
    return codes.issue(school_of(request), account.user, OneTimeCode.Purpose.TWO_STEP)


def _pending(request) -> tuple[dict, SchoolAccount]:
    pending = http(request).session.get(PENDING_KEY)
    expired = ApiError(
        "Your sign-in timed out. Sign in again.", code="two_step_expired", status=400
    )
    if not pending or pending["until"] < timezone.now().timestamp():
        http(request).session.pop(PENDING_KEY, None)
        raise expired
    account = (
        SchoolAccount.objects.select_related("user", "role").filter(user_id=pending["user"]).first()
    )
    if (
        account is None
        or account.credentials_version != pending["version"]
        or account.status != SchoolAccount.Status.ACTIVE
    ):
        http(request).session.pop(PENDING_KEY, None)
        raise expired
    return pending, account


def verify_two_step(request, *, code: str, method: str, trust_device: bool) -> Outcome:
    pending, account = _pending(request)
    session = http(request).session
    if pending["attempts"] >= PENDING_ATTEMPTS:
        session.pop(PENDING_KEY, None)
        raise _locked()

    ok = False
    if method == "totp" and account.authenticator_ready:
        step = totp.verify(account.totp_secret, code, last_used_step=account.totp_last_step)
        ok = step is not None and bool(
            SchoolAccount.objects.filter(pk=account.pk)
            .exclude(totp_last_step__gte=step)
            .update(totp_last_step=step)
        )
    elif method == "sms" and account.user.phone:
        ok = codes.verify(account.user, OneTimeCode.Purpose.TWO_STEP, code)

    if not ok:
        pending["attempts"] += 1
        session[PENDING_KEY] = pending
        record_event(
            "access.sign_in_failed",
            actor=account.user,
            target=account,
            summary="Wrong two-step code",
            request=http(request),
        )
        raise InvalidCode(
            "That code isn’t right or has expired."
            + (" Check the SMS, or send a new code." if method == "sms" else "")
        )

    session.pop(PENDING_KEY, None)
    if method == "sms" and account.two_step_method == SchoolAccount.TwoStep.OFF:
        # Required by the role and done by SMS: that's now their method.
        SchoolAccount.objects.filter(pk=account.pk).update(
            two_step_method=SchoolAccount.TwoStep.SMS, phone_verified_at=timezone.now()
        )
        account.refresh_from_db()
    trusted = sessions.trust_this_device(request, account) if trust_device else None
    sessions.start(request, account, method=pending["via"], remember=pending["remember"])
    return Outcome("signed_in", account=account, trusted_cookie=trusted)


def resend_two_step(request) -> codes.CodeSent:
    _, account = _pending(request)
    if not account.user.phone:
        raise ApiError("There’s no phone number on this account.", code="no_phone")
    return _send_two_step_code(request, account)


# --- one-time SMS code ------------------------------------------------------------------------


def request_code(request, *, phone: str) -> codes.CodeSent:
    """Always answers the same way: a code is only sent to an account that can use one."""
    parsed = parse_identifier(phone)
    if parsed is None or parsed.kind != "phone":
        raise ApiError(
            "Enter a Ghana phone number, like 024 123 4567.",
            code="invalid_phone",
            extra={"phone": ["Enter a Ghana phone number, like 024 123 4567."]},
        )
    codes.check_limits(OneTimeCode.Purpose.SIGN_IN, parsed.value)
    account = find_account(parsed)
    if account is None or not account.can_sign_in:
        return codes.masked(parsed.value)
    return codes.issue(school_of(request), account.user, OneTimeCode.Purpose.SIGN_IN)


def verify_code(request, *, phone: str, code: str, remember: bool) -> Outcome:
    parsed = parse_identifier(phone)
    if parsed is None or parsed.kind != "phone":
        raise InvalidCode()
    if _failures_exceeded(parsed):
        raise _locked()
    account = find_account(parsed)
    if account is None or not codes.verify(account.user, OneTimeCode.Purpose.SIGN_IN, code):
        _record_failure(parsed, account, request)
        raise InvalidCode()
    _blocked(account)
    if not account.can_sign_in:
        raise InvalidCode()
    if account.two_step_on or account.two_step_enforced:
        raise ApiError(
            "Your account uses two-step verification. Sign in with your password instead.",
            code="password_required",
            status=403,
        )
    sessions.start(request, account, method="sms_code", remember=remember)
    return Outcome("signed_in", account=account)

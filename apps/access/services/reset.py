"""Forgotten passwords (screens 10 and 11).

- By email: a link that works once, for 60 minutes.
- By SMS: a 6-digit code; entering it gives the same kind of link token, for 15 minutes.
- A School Admin can also send someone a reset (Settings → Users): a link by email, or by
  SMS for people without an email address.

The request always gets the same answer, whether or not an account matches.
"""

from datetime import timedelta

from django.utils import timezone

from apps.audit.services import record_event
from apps.core.errors import ApiError
from apps.core.ghana import mask_ghana_phone
from apps.core.identifiers import parse_identifier
from apps.core.tokens import hash_token, new_token
from apps.tenancy.context import atomic

from ..models import OneTimeCode, PasswordResetLink, SchoolAccount
from . import codes, passwords, sessions
from .common import queue_email, queue_sms, rate_limit, retry_error, school_context, school_url
from .signin import InvalidCode, find_account

LINK_MINUTES = 60
AFTER_CODE_MINUTES = 15

EMAIL, SMS = "email", "sms"


class InvalidResetLink(ApiError):
    status_code = 400
    default_code = "invalid_reset_link"
    default_detail = "This reset link has expired or was already used. Ask for a new one."


def _can_reset(account: SchoolAccount | None) -> bool:
    return (
        account is not None
        and account.status == SchoolAccount.Status.ACTIVE
        and not account.is_deleted
        and account.user.is_active
    )


def _new_link(account: SchoolAccount, *, minutes: int, by=None) -> str:
    now = timezone.now()
    PasswordResetLink.objects.filter(user=account.user, used_at__isnull=True).update(used_at=now)
    token = new_token()
    PasswordResetLink.objects.create(
        user=account.user,
        token_hash=hash_token(token),
        expires_at=now + timedelta(minutes=minutes),
        requested_by=by,
    )
    return token


def _email_link(school, account: SchoolAccount, token: str, *, by=None) -> None:
    queue_email(
        school,
        to=account.user.email,
        template="school_password_reset",
        context={
            **school_context(school),
            "full_name": account.user.full_name,
            "url": school_url(school, f"/reset-password?token={token}"),
            "minutes": LINK_MINUTES,
            "requested_by": by.full_name if by is not None else "",
        },
        purpose="access.password_reset",
        key=f"reset:{hash_token(token)[:24]}:email",
        redact_body=True,
    )


def request_reset(request, school, *, identifier: str, channel: str) -> dict:
    parsed = parse_identifier(identifier)
    if parsed is None:
        raise ApiError(
            "Enter the email or phone number on your account.",
            code="invalid_identifier",
            extra={"identifier": ["Enter an email address or a Ghana phone number."]},
        )
    account = find_account(parsed)
    usable = _can_reset(account)

    if channel == SMS:
        phone = account.user.phone if usable and account.user.phone else None
        limit_on = parsed.value if parsed.kind == "phone" else f"email:{parsed.value}"
        codes.check_limits(OneTimeCode.Purpose.PASSWORD_RESET, limit_on)
        if phone:
            with atomic():
                codes.issue(school, account.user, OneTimeCode.Purpose.PASSWORD_RESET)
                _audit_requested(request, account, "SMS code")
        return {
            "channel": SMS,
            # Only echo a number the person typed themselves.
            "sent_to": mask_ghana_phone(parsed.value) if parsed.kind == "phone" else "",
            "expires_in_seconds": codes.CODE_MINUTES * 60,
            "resend_after_seconds": codes.RESEND_SECONDS,
        }

    wait = rate_limit(f"reset-email:{parsed.value}", limit=5, window_seconds=3600)
    if wait:
        raise retry_error(wait, "Too many reset requests. Try again in an hour.")
    if usable and account.user.email:
        with atomic():
            token = _new_link(account, minutes=LINK_MINUTES)
            _email_link(school, account, token)
            _audit_requested(request, account, "email link")
    return {"channel": EMAIL, "sent_to": ""}


def _audit_requested(request, account: SchoolAccount, how: str) -> None:
    record_event(
        "access.password_reset_requested",
        actor=account.user,
        target=account,
        summary=f"By {how}",
        request=getattr(request, "_request", request),
    )


def verify_code(*, phone: str, code: str) -> str:
    """SMS route: the right code gives a token for the "Set a new password" step."""
    parsed = parse_identifier(phone)
    account = find_account(parsed) if parsed and parsed.kind == "phone" else None
    if not _can_reset(account) or not codes.verify(
        account.user, OneTimeCode.Purpose.PASSWORD_RESET, code
    ):
        raise InvalidCode()
    with atomic():
        return _new_link(account, minutes=AFTER_CODE_MINUTES)


def send_for_admin(school, account: SchoolAccount, *, by, request=None) -> str:
    """Settings → Users → Reset password. Returns how it was sent."""
    if account.status != SchoolAccount.Status.ACTIVE:
        raise ApiError(
            f"{account.user.full_name} hasn’t joined yet. Resend the invitation instead.",
            code="not_joined",
        )
    with atomic():
        token = _new_link(account, minutes=LINK_MINUTES, by=by)
        if account.user.email:
            _email_link(school, account, token, by=by)
            how = "email"
        elif account.user.phone:
            queue_sms(
                school,
                to=account.user.phone,
                message=(
                    f"{school.name}: {by.full_name} sent you a link to set a new password "
                    f"(expires in {LINK_MINUTES} minutes): "
                    f"{school_url(school, f'/reset-password?token={token}')}"
                ),
                purpose="access.password_reset",
                key=f"reset:{hash_token(token)[:24]}:sms",
            )
            how = "SMS"
        else:
            raise ApiError("This person has no email or phone number.", code="no_contact")
        record_event(
            "access.password_reset_sent",
            actor=by,
            target=account,
            summary=f"To {account.user.full_name} by {how}",
            request=request,
        )
    return how


def find_link(token: str) -> tuple[PasswordResetLink, SchoolAccount]:
    link = PasswordResetLink.objects.filter(token_hash=hash_token(token or "")).first()
    if link is None or not link.is_usable():
        raise InvalidResetLink()
    account = SchoolAccount.objects.select_related("user", "role").filter(user=link.user).first()
    if not _can_reset(account):
        raise InvalidResetLink()
    return link, account


def inspect(token: str) -> dict:
    """ "Choose a strong password for a.owusu@northbridge.edu.gh." """
    _, account = find_link(token)
    user = account.user
    return {
        "account": user.email or mask_ghana_phone(user.phone or ""),
        "full_name": user.full_name,
    }


def complete(
    request,
    school,
    *,
    token: str,
    password: str,
    confirm_password: str,
    sign_out_other_devices: bool = True,
) -> SchoolAccount:
    with atomic():
        link, account = find_link(token)
        passwords.validate(password, confirm=confirm_password, user=account.user)
        if not PasswordResetLink.objects.filter(pk=link.pk, used_at__isnull=True).update(
            used_at=timezone.now()
        ):
            raise InvalidResetLink()
        passwords.set_password(account.user, password)
        SchoolAccount.objects.filter(pk=account.pk).update(failed_sign_ins=0, locked_until=None)
        # Django ties every session to the password, so they all end anyway; this also
        # forgets trusted devices. (The checkbox on screen 11 is kept for clarity.)
        sessions.end_all_sessions(account)
        record_event(
            "access.password_reset",
            actor=account.user,
            target=account,
            summary="Set a new password · signed out everywhere",
            request=getattr(request, "_request", request),
        )
        notify_password_changed(school, account)
    return account


def notify_password_changed(school, account: SchoolAccount) -> None:
    """A heads-up by email, in case it wasn't them."""
    if not account.user.email:
        return
    queue_email(
        school,
        to=account.user.email,
        template="school_password_changed",
        context={
            **school_context(school),
            "full_name": account.user.full_name,
            "when": timezone.localtime().strftime("%H:%M"),
            "forgot_url": school_url(school, "/forgot-password"),
        },
        purpose="access.password_changed",
        key=f"password-changed:{account.pk}:{timezone.now():%Y%m%d%H%M%S%f}",
    )

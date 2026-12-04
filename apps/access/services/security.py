"""My profile & account security (Settings → My profile, screen 10)."""

from django.conf import settings
from django.contrib.auth import get_user_model
from django.utils import timezone

from apps.audit.services import record_event
from apps.console import totp
from apps.core.errors import ApiError, Conflict
from apps.core.identifiers import parse_identifier
from apps.tenancy.context import atomic

from ..models import OneTimeCode, SchoolAccount
from . import codes, passwords, sessions
from .common import http
from .reset import notify_password_changed

SETUP_SECRET_KEY = "school_totp_setup_secret"  # noqa: S105 (a session key name)


class WrongPassword(ApiError):
    status_code = 400
    default_code = "wrong_password"
    default_detail = "Your current password isn’t right."


def _check_current(account: SchoolAccount, current_password: str) -> None:
    if not account.user.check_password(current_password or ""):
        raise WrongPassword(extra={"current_password": ["Your current password isn’t right."]})


def update_profile(request, account: SchoolAccount, data: dict) -> SchoolAccount:
    """Name and display title freely; email and phone need the current password."""
    user = account.user
    changes = []
    email = data.get("email", user.email)
    phone = data.get("phone", user.phone)
    contact_changed = (email or None) != (user.email or None) or (phone or None) != (
        user.phone or None
    )
    if contact_changed:
        _check_current(account, data.get("current_password", ""))
        if not email and not phone:
            raise ApiError("Keep an email address or a phone number.", code="no_contact")
        User = get_user_model()
        if email and User.objects.filter(email__iexact=email).exclude(pk=user.pk).exists():
            raise Conflict(
                "Someone else at this school uses that email.",
                code="email_taken",
                extra={"email": ["Someone else at this school uses that email."]},
            )
        if phone and User.objects.filter(phone=phone).exclude(pk=user.pk).exists():
            raise Conflict(
                "Someone else at this school uses that number.",
                code="phone_taken",
                extra={"phone": ["Someone else at this school uses that number."]},
            )
    with atomic():
        for field, value in (("full_name", data.get("full_name")),):
            if value is not None and value.strip() != getattr(user, field):
                setattr(user, field, value.strip())
                changes.append("name")
        if contact_changed:
            if (email or None) != (user.email or None):
                changes.append("email")
            if (phone or None) != (user.phone or None):
                changes.append("phone")
                if account.two_step_method == SchoolAccount.TwoStep.SMS:
                    # A new number has to be confirmed before codes go to it.
                    account.two_step_method = SchoolAccount.TwoStep.OFF
                    account.phone_verified_at = None
            user.email = email or None
            user.phone = phone or None
        user.save()
        title = data.get("display_title")
        if title is not None and title.strip() != account.display_title:
            account.display_title = title.strip()
            changes.append("display title")
        account.save()
        if changes:
            record_event(
                "access.profile_updated",
                actor=user,
                target=account,
                summary="Changed " + ", ".join(changes),
                request=http(request),
            )
    return account


def change_password(
    request, account: SchoolAccount, *, current_password: str, new_password: str, confirm: str
) -> None:
    """Signs out every other device (this one stays signed in)."""
    _check_current(account, current_password)
    passwords.validate(new_password, confirm=confirm, user=account.user)
    with atomic():
        passwords.set_password(account.user, new_password)
        sessions.end_all_sessions(account, keep_request=request)
        record_event(
            "access.password_changed",
            actor=account.user,
            target=account,
            summary="Changed their password · signed out of other devices",
            request=http(request),
        )
        notify_password_changed(_school(request), account)
    # Django ties each session to the password hash: keep this one valid (it also gives the
    # session a new key, so move this device's row with it).
    from django.contrib.auth import update_session_auth_hash

    from ..models import DeviceSession

    update_session_auth_hash(http(request), account.user)
    device_id = sessions.current_device_id(request)
    if device_id:
        DeviceSession.objects.filter(pk=device_id).update(
            session_key=http(request).session.session_key
        )


def _school(request):
    return http(request).school


# --- two-step verification --------------------------------------------------------------------


def _required_reason(account: SchoolAccount) -> str:
    from apps.access.platform_rules import two_step_forced

    if account.role.requires_two_step or two_step_forced(account.role):
        return f"Required for {account.role.name}s"
    return "Required by your school" if account.two_step_required else ""


def two_step_state(account: SchoolAccount) -> dict:
    phone = account.user.phone
    from apps.core.ghana import mask_ghana_phone

    return {
        "enabled": account.two_step_on,
        "method": account.two_step_method or None,
        "required": account.two_step_enforced,
        "required_reason": _required_reason(account),
        # Signed in without it, but it's required and there's no phone for SMS.
        "setup_required": account.two_step_enforced and not account.two_step_on and not phone,
        "sms_to": mask_ghana_phone(phone) if phone else None,
        "authenticator_ready": account.authenticator_ready,
    }


def start_sms(request, account: SchoolAccount) -> codes.CodeSent:
    phone = account.user.phone
    if not phone:
        raise ApiError(
            "Add a phone number to your profile first.",
            code="no_phone",
            extra={"phone": ["Add a phone number first."]},
        )
    codes.check_limits(OneTimeCode.Purpose.VERIFY_PHONE, phone)
    with atomic():
        return codes.issue(_school(request), account.user, OneTimeCode.Purpose.VERIFY_PHONE)


def confirm_sms(request, account: SchoolAccount, *, code: str) -> SchoolAccount:
    from .signin import InvalidCode

    if not codes.verify(account.user, OneTimeCode.Purpose.VERIFY_PHONE, code):
        raise InvalidCode()
    now = timezone.now()
    SchoolAccount.objects.filter(pk=account.pk).update(
        two_step_method=SchoolAccount.TwoStep.SMS, phone_verified_at=now
    )
    account.refresh_from_db()
    record_event(
        "access.two_step_enabled",
        actor=account.user,
        target=account,
        summary="SMS codes",
        request=http(request),
    )
    return account


def start_authenticator(request, account: SchoolAccount) -> dict:
    """A new secret to scan. It only takes effect after confirm_authenticator()."""
    secret = totp.new_secret()
    http(request).session[SETUP_SECRET_KEY] = secret
    label = account.user.email or account.user.phone or account.user.full_name
    issuer = f"{_school(request).name} ({settings.PRODUCT_NAME})"
    return {
        "secret": secret,
        "otpauth_uri": totp.provisioning_uri(secret, account=label, issuer=issuer),
    }


def confirm_authenticator(request, account: SchoolAccount, *, code: str) -> SchoolAccount:
    from .signin import InvalidCode

    secret = http(request).session.get(SETUP_SECRET_KEY)
    if not secret:
        raise ApiError("Start again: scan a new code.", code="setup_expired")
    step = totp.verify(secret, code)
    if step is None:
        raise InvalidCode("That code isn’t right. Check the time on your phone and try again.")
    SchoolAccount.objects.filter(pk=account.pk).update(
        two_step_method=SchoolAccount.TwoStep.AUTHENTICATOR,
        totp_secret=secret,
        totp_confirmed_at=timezone.now(),
        totp_last_step=step,
    )
    http(request).session.pop(SETUP_SECRET_KEY, None)
    account.refresh_from_db()
    record_event(
        "access.two_step_enabled",
        actor=account.user,
        target=account,
        summary="Authenticator app",
        request=http(request),
    )
    return account


def disable(request, account: SchoolAccount, *, current_password: str) -> SchoolAccount:
    if account.two_step_enforced:
        raise ApiError(
            "Two-step verification is required for your account and can’t be turned off.",
            code="two_step_required",
            status=403,
        )
    _check_current(account, current_password)
    SchoolAccount.objects.filter(pk=account.pk).update(
        two_step_method=SchoolAccount.TwoStep.OFF,
        totp_secret="",
        totp_confirmed_at=None,
        totp_last_step=None,
    )
    account.refresh_from_db()
    sessions.end_all_sessions(account, keep_request=request)
    record_event(
        "access.two_step_disabled",
        actor=account.user,
        target=account,
        request=http(request),
    )
    return account


def parse_phone(value: str | None) -> str | None:
    if not value:
        return None
    parsed = parse_identifier(value)
    return parsed.value if parsed and parsed.kind == "phone" else None

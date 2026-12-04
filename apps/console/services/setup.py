"""Invitation and 2-step-reset links: create, email, open, complete."""

import logging

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.utils import timezone
from rest_framework import serializers

from apps.audit.services import record_event
from apps.core.errors import ApiError
from apps.core.tokens import hash_token, new_token

from .. import roles, totp
from ..models import StaffAccount, StaffSetupLink
from .auth import end_all_sessions, start_session

logger = logging.getLogger(__name__)
User = get_user_model()


class LinkInvalid(ApiError):
    status_code = 400
    default_code = "link_invalid"
    default_detail = (
        "This link has expired or has already been used. Ask a Super Admin for a new one."
    )


def setup_url(token: str) -> str:
    return f"{settings.CONSOLE_URL}/setup?token={token}"


def _queue_email(link: StaffSetupLink, token: str, inviter_name: str) -> None:
    from ..tasks import send_setup_email

    url = setup_url(token)
    transaction.on_commit(lambda: send_setup_email.delay(link.pk, url, inviter_name))


def invite(*, email: str, full_name: str, role: str, by: StaffAccount, request=None):
    email = email.strip().lower()
    if role not in roles.ROLES:
        raise serializers.ValidationError({"role": ["Choose a role."]})
    if StaffAccount.objects.filter(user__email__iexact=email).exists():
        raise serializers.ValidationError({"email": ["This person is already on the team."]})
    with transaction.atomic():
        # One open invitation per email: a new one replaces the old.
        StaffSetupLink.objects.filter(
            email__iexact=email,
            purpose=StaffSetupLink.Purpose.INVITE,
            used_at__isnull=True,
            revoked_at__isnull=True,
        ).update(revoked_at=timezone.now())
        token = new_token()
        link = StaffSetupLink.objects.create(
            purpose=StaffSetupLink.Purpose.INVITE,
            email=email,
            full_name=full_name.strip(),
            role=role,
            token_hash=hash_token(token),
            created_by=by.user,
        )
        record_event(
            "staff.invited",
            actor=by.user,
            target=link,
            summary=f"Invited {full_name.strip()} ({email}) as {roles.role_label(role)}",
            request=request,
        )
        _queue_email(link, token, by.user.full_name)
    return link


def resend(link: StaffSetupLink, *, by: StaffAccount, request=None) -> StaffSetupLink:
    if link.used_at or link.revoked_at:
        raise ApiError("This invitation was already used or revoked.", code="link_closed")
    with transaction.atomic():
        token = new_token()
        link.token_hash = hash_token(token)
        link.expires_at = timezone.now() + (link.expires_at - link.created_at)
        link.pending_totp_secret = ""
        link.save(update_fields=["token_hash", "expires_at", "pending_totp_secret", "updated_at"])
        record_event(
            "staff.invitation_resent",
            actor=by.user,
            target=link,
            summary=f"Resent the invitation to {link.email}",
            request=request,
        )
        _queue_email(link, token, by.user.full_name)
    return link


def revoke(link: StaffSetupLink, *, by: StaffAccount, request=None) -> None:
    if link.used_at:
        raise ApiError("This invitation was already accepted.", code="link_closed")
    if link.revoked_at is None:
        link.revoked_at = timezone.now()
        link.save(update_fields=["revoked_at", "updated_at"])
        record_event(
            "staff.invitation_revoked",
            actor=by.user,
            target=link,
            summary=f"Revoked the invitation to {link.email}",
            request=request,
        )


def reset_two_step(account: StaffAccount, *, by: StaffAccount | None, request=None) -> str:
    """Turn off the person's authenticator, end their sessions and email a setup link.

    Returns the link (management commands print it when no email can be sent).
    """
    with transaction.atomic():
        StaffSetupLink.objects.filter(
            account=account,
            purpose=StaffSetupLink.Purpose.RESET_TWO_STEP,
            used_at__isnull=True,
            revoked_at__isnull=True,
        ).update(revoked_at=timezone.now())
        account.totp_secret = ""
        account.totp_confirmed_at = None
        account.totp_last_step = None
        account.save(
            update_fields=["totp_secret", "totp_confirmed_at", "totp_last_step", "updated_at"]
        )
        end_all_sessions(account)
        token = new_token()
        link = StaffSetupLink.objects.create(
            purpose=StaffSetupLink.Purpose.RESET_TWO_STEP,
            email=account.user.email,
            full_name=account.user.full_name,
            role=account.role,
            account=account,
            token_hash=hash_token(token),
            created_by=by.user if by else None,
        )
        record_event(
            "staff.two_step_reset",
            actor=by.user if by else None,
            actor_label="" if by else "Command line",
            target=account,
            summary=f"Reset 2-step for {account.user.full_name}; setup link emailed",
            request=request,
        )
        _queue_email(link, token, by.user.full_name if by else settings.PRODUCT_NAME)
    return setup_url(token)


# --- the person opening the link ---------------------------------------------------------


def find_link(token: str) -> StaffSetupLink:
    link = (
        StaffSetupLink.objects.select_related("account__user")
        .filter(token_hash=hash_token(token or ""))
        .first()
    )
    if link is None or not link.is_usable():
        raise LinkInvalid()
    return link


def inspect(token: str) -> tuple[StaffSetupLink, str]:
    """The link's details plus the authenticator secret to scan (created on first open)."""
    with transaction.atomic():
        link = StaffSetupLink.objects.select_for_update().get(pk=find_link(token).pk)
        if not link.pending_totp_secret:
            link.pending_totp_secret = totp.new_secret()
            link.save(update_fields=["pending_totp_secret", "updated_at"])
    return link, link.pending_totp_secret


def _check_password(password: str, user) -> None:
    try:
        validate_password(password, user=user)
    except DjangoValidationError as error:
        raise serializers.ValidationError({"password": list(error.messages)}) from error


def complete(request, *, token: str, password: str, code: str, full_name: str = ""):
    """Finish an invitation (set name, password and authenticator) or a 2-step reset
    (confirm password, set a new authenticator). Signs the person in."""
    with transaction.atomic():
        link = StaffSetupLink.objects.select_for_update().get(pk=find_link(token).pk)
        if not link.is_usable():
            raise LinkInvalid()
        if not link.pending_totp_secret:
            raise ApiError(
                "Open the link again to see your authenticator code.", code="setup_not_started"
            )
        step = totp.verify(link.pending_totp_secret, code)
        if step is None:
            raise serializers.ValidationError(
                {"code": ["That code isn’t right. Check the time on your phone and try again."]}
            )

        now = timezone.now()
        if link.purpose == StaffSetupLink.Purpose.INVITE:
            name = (full_name or link.full_name).strip()
            if len(name) < 2:
                raise serializers.ValidationError({"full_name": ["Enter your full name."]})
            user = User.objects.filter(email__iexact=link.email).first()
            if user is not None and StaffAccount.objects.filter(user=user).exists():
                raise LinkInvalid("You’re already on the team. Sign in instead.")
            if user is None:
                user = User(email=link.email, full_name=name)
            else:
                user.full_name = name
            _check_password(password, user)
            user.set_password(password)
            user.is_active = True
            user.save()
            account = StaffAccount.objects.create(
                user=user,
                role=link.role,
                totp_secret=link.pending_totp_secret,
                totp_confirmed_at=now,
                totp_last_step=step,
                invited_by=link.created_by,
            )
            action, summary = "staff.joined", f"{name} joined as {account.role_label}"
        else:
            account = link.account
            if account is None or not account.user.check_password(password):
                raise serializers.ValidationError({"password": ["That password isn’t right."]})
            account.totp_secret = link.pending_totp_secret
            account.totp_confirmed_at = now
            account.totp_last_step = step
            account.failed_sign_ins = 0
            account.locked_until = None
            account.save()
            action, summary = "staff.setup_completed", "Set up a new authenticator"

        link.used_at = now
        link.save(update_fields=["used_at", "updated_at"])
        record_event(action, actor=account.user, target=account, summary=summary, request=request)

    start_session(request, account)
    return account

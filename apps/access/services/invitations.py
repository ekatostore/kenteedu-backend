"""Inviting people to a school, and accepting an invitation (screen 09, "Invite users").

An invited person has a SchoolAccount with status "invited" and no password. The link
(email and/or SMS) works once and expires in 72 hours. Sending it again replaces the
previous link. Accepting sets the password, turns the account on and signs them in.
"""

from dataclasses import dataclass

from django.contrib.auth import get_user_model
from django.db.models import Q
from django.utils import timezone

from apps.audit.services import record_event
from apps.core.errors import ApiError, Conflict
from apps.core.ghana import format_ghana_phone
from apps.core.identifiers import parse_identifier
from apps.core.tokens import hash_token, new_token
from apps.school.models import INVITATION_HOURS, SchoolInvitation
from apps.tenancy.context import atomic

from ..models import Role, SchoolAccount
from . import passwords, sessions
from .common import queue_email, queue_sms, school_context, school_url


class InvalidInvitation(ApiError):
    status_code = 400
    default_code = "invalid_invitation"
    default_detail = (
        "This invitation link has expired or was already used. Ask your school to send a new one."
    )


@dataclass(frozen=True)
class Invitee:
    full_name: str
    identifier: str  # email or Ghana phone
    role: Role
    phone: str = ""  # an extra phone for an email invitee (for SMS two-step)


def _existing_user(email: str | None, phone: str | None):
    User = get_user_model()
    condition = Q()
    if email:
        condition |= Q(email__iexact=email)
    if phone:
        condition |= Q(phone=phone)
    return User.objects.filter(condition).first() if condition else None


def invite(
    school,
    invitee: Invitee,
    *,
    by,
    send_email: bool = True,
    send_sms: bool = True,
    require_two_step: bool = False,
    request=None,
) -> SchoolAccount:
    parsed = parse_identifier(invitee.identifier)
    if parsed is None:
        raise ApiError(
            "Enter an email address or a Ghana phone number.",
            code="invalid_identifier",
            extra={"identifier": ["Enter an email address or a Ghana phone number."]},
        )
    email = parsed.value if parsed.kind == "email" else None
    extra_phone = parse_identifier(invitee.phone) if invitee.phone else None
    phone = parsed.value if parsed.kind == "phone" else (extra_phone.value if extra_phone else None)
    if invitee.role.key == "super_admin" and not _is_super_admin(by):
        raise ApiError(
            "Only a Super Admin can invite another Super Admin.", code="forbidden", status=403
        )

    with atomic():
        user = _existing_user(email, phone)
        if user is not None:
            if SchoolAccount.all_objects.filter(user=user).exists():
                raise Conflict(
                    f"{user.full_name} already has an account at this school.",
                    code="already_has_account",
                )
        else:
            user = get_user_model().objects.create_user(
                email, password=None, full_name=invitee.full_name.strip(), phone=phone
            )
        account = SchoolAccount.objects.create(
            user=user,
            role=invitee.role,
            status=SchoolAccount.Status.INVITED,
            two_step_required=require_two_step,
            invited_by=by,
        )
        channels = _channels(account, send_email=send_email, send_sms=send_sms)
        if not channels:
            raise ApiError(
                "Choose how to send the invitation: email, SMS or both.", code="no_channel"
            )
        send(school, account, channels=channels, by=by)
        record_event(
            "access.user_invited",
            actor=by,
            target=account,
            summary=f"{user.full_name} as {invitee.role.name} · by {' and '.join(channels)}",
            request=request,
        )
    return account


def _is_super_admin(user) -> bool:
    if user is None:
        return True  # the platform (provisioning, support) acts as a Super Admin
    account = SchoolAccount.objects.filter(user=user).select_related("role").first()
    return account is not None and account.role.key == "super_admin"


def _channels(account: SchoolAccount, *, send_email: bool, send_sms: bool) -> list[str]:
    channels = []
    if send_email and account.user.email:
        channels.append("email")
    if send_sms and account.user.phone:
        channels.append("sms")
    return channels


def send(school, account: SchoolAccount, *, channels: list[str], by=None) -> SchoolInvitation:
    """A new link (the previous one stops working), sent after the transaction commits."""
    now = timezone.now()
    SchoolInvitation.objects.filter(
        account=account, accepted_at__isnull=True, revoked_at__isnull=True
    ).update(revoked_at=now)
    token = new_token()
    invitation = SchoolInvitation.objects.create(
        account=account,
        email=account.user.email or "",
        phone=account.user.phone or "",
        full_name=account.user.full_name,
        role=account.role.key,
        channels=channels,
        invited_by=by,
        token_hash=hash_token(token),
    )
    url = school_url(school, f"/accept-invitation?token={token}")
    inviter = by.full_name if by is not None else f"The {school.name} team"
    key = f"invitation:{invitation.public_id}"
    if "email" in channels:
        queue_email(
            school,
            to=account.user.email,
            template="school_user_invitation",
            context={
                **school_context(school),
                "full_name": account.user.full_name,
                "role_name": account.role.name,
                "inviter": inviter,
                "url": url,
                "hours": INVITATION_HOURS,
            },
            purpose="access.invitation",
            key=f"{key}:email",
            redact_body=True,
        )
    if "sms" in channels:
        queue_sms(
            school,
            to=account.user.phone,
            message=(
                f"{school.name}: {inviter} invited you to sign in as {account.role.name}. "
                f"Set your password here (expires in {INVITATION_HOURS // 24} days): {url}"
            ),
            purpose="access.invitation",
            key=f"{key}:sms",
        )
    return invitation


def resend(school, account: SchoolAccount, *, by, request=None) -> SchoolInvitation:
    if account.status != SchoolAccount.Status.INVITED:
        raise ApiError(f"{account.user.full_name} has already joined.", code="already_joined")
    previous = account.invitations.first()
    channels = (previous.channels if previous else None) or _channels(
        account, send_email=True, send_sms=True
    )
    with atomic():
        invitation = send(school, account, channels=channels, by=by)
        record_event(
            "access.invitation_resent",
            actor=by,
            target=account,
            summary=f"To {account.user.full_name} by {' and '.join(channels)}",
            request=request,
        )
    return invitation


def revoke_all(account: SchoolAccount) -> None:
    SchoolInvitation.objects.filter(
        account=account, accepted_at__isnull=True, revoked_at__isnull=True
    ).update(revoked_at=timezone.now())


# --- opening and accepting a link (screen 09) --------------------------------------------------


def _tell_admins(school, account: SchoolAccount, user) -> None:
    """The bell on screen 07/03: "New staff joined · Comfort Addo accepted her invitation"."""
    from apps.communication.services import notify as notifier
    from apps.notifications.events import STAFF_JOINED

    admins = [
        a for a in notifier.staff_with("users", "view", whole_school=True) if a.pk != account.pk
    ]
    notifier.notify(
        school,
        STAFF_JOINED,
        accounts=admins,
        title="New staff joined",
        body=f"{user.full_name} accepted their invitation ({account.role.name})",
        link="/settings/users",
        dedupe=f"joined:{account.public_id}",
    )


def find(token: str) -> SchoolInvitation:
    invitation = (
        SchoolInvitation.objects.select_related("account__user", "account__role")
        .filter(token_hash=hash_token(token or ""))
        .first()
    )
    if invitation is None or not invitation.is_usable():
        raise InvalidInvitation()
    return invitation


def _account_for(invitation: SchoolInvitation) -> SchoolAccount:
    """Invitations made by provisioning (Phase 3) may not have an account yet."""
    if invitation.account is not None:
        return invitation.account
    Role.ensure_defaults()
    user = _existing_user(invitation.email or None, invitation.phone or None)
    if user is None:
        user = get_user_model().objects.create_user(
            invitation.email or None,
            password=None,
            full_name=invitation.full_name,
            phone=invitation.phone or None,
        )
    account, _ = SchoolAccount.objects.get_or_create(
        user=user,
        defaults={"role": Role.objects.get(key=invitation.role), "status": "invited"},
    )
    SchoolInvitation.objects.filter(pk=invitation.pk).update(account=account)
    return account


def summary(school, invitation: SchoolInvitation) -> dict:
    """The left panel of screen 09: who it's for and the school's plan."""
    from apps.tenancy.models import Subscription

    subscription = Subscription.objects.select_related("plan").filter(school_id=school.pk).first()
    plan = None
    if subscription is not None:
        plan = {
            "label": subscription.plan.label,
            "price_per_student": subscription.plan.price_per_student,
            "per": subscription.plan.per,
            "trial_ends_on": subscription.trial_ends_on,
        }
    account = invitation.account
    role_name = account.role.name if account else invitation.role.replace("_", " ").title()
    return {
        "full_name": invitation.full_name,
        "email": invitation.email,
        "phone": format_ghana_phone(invitation.phone) if invitation.phone else "",
        "role": {"key": invitation.role, "name": role_name},
        "two_step_recommended": invitation.role in {"super_admin", "school_admin"},
        "two_step_required": bool(account and account.two_step_enforced)
        or invitation.role in {"super_admin", "school_admin"},
        "expires_at": invitation.expires_at,
        "school": {"name": school.name, "sign_in_address": school.address, "plan": plan},
    }


def accept(
    request,
    school,
    *,
    token: str,
    full_name: str,
    password: str,
    confirm_password: str,
    enable_two_step: bool,
    accept_terms: bool,
) -> SchoolAccount:
    if not accept_terms:
        raise ApiError(
            "Accept the terms and data processing agreement to continue.",
            code="terms_required",
            extra={"accept_terms": ["Accept the terms to continue."]},
        )
    with atomic():
        invitation = find(token)
        account = _account_for(invitation)
        locked = (
            SchoolAccount.objects.select_for_update()
            .select_related("user", "role")
            .get(pk=account.pk)
        )
        if locked.status == SchoolAccount.Status.SUSPENDED:
            raise InvalidInvitation()
        passwords.validate(password, confirm=confirm_password, user=locked.user)
        user = locked.user
        user.full_name = full_name.strip() or user.full_name
        user.save(update_fields=["full_name"])
        passwords.set_password(user, password)
        now = timezone.now()
        locked.status = SchoolAccount.Status.ACTIVE
        locked.joined_at = locked.joined_at or now
        locked.terms_accepted_at = now
        if enable_two_step and user.phone and not locked.two_step_on:
            locked.two_step_method = SchoolAccount.TwoStep.SMS
        if enable_two_step and not user.phone:
            locked.two_step_required = True  # they're asked to set up an authenticator app
        locked.save()
        SchoolInvitation.objects.filter(pk=invitation.pk).update(accepted_at=now)
        revoke_all(locked)
        record_event(
            "access.invitation_accepted",
            actor=user,
            target=locked,
            summary=f"Joined as {locked.role.name}",
            request=getattr(request, "_request", request),
        )
        if locked.role.kind == "staff":
            _tell_admins(school, locked, user)
    locked.refresh_from_db()
    sessions.start(request, locked, method="invitation", remember=False)
    return locked

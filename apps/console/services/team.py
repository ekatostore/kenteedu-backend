"""Changing roles and access on the team (screen 10). Super Admins only (team.manage)."""

from django.db import transaction
from django.utils import timezone

from apps.audit.services import record_event
from apps.core.errors import ApiError

from .. import roles
from ..models import StaffAccount
from .auth import end_all_sessions


class CannotChangeSelf(ApiError):
    default_code = "cannot_change_self"
    default_detail = "You can’t change your own role or access. Ask another Super Admin."


class LastSuperAdmin(ApiError):
    default_code = "last_super_admin"
    default_detail = "The platform needs at least one active Super Admin."


def _guard(target: StaffAccount, by: StaffAccount, *, removing_super_admin: bool) -> None:
    if target.pk == by.pk:
        raise CannotChangeSelf()
    if removing_super_admin and target.role == roles.SUPER_ADMIN and target.is_active:
        others = (
            StaffAccount.objects.select_for_update()
            .filter(role=roles.SUPER_ADMIN, is_active=True, user__is_active=True)
            .exclude(pk=target.pk)
        )
        if not others.exists():
            raise LastSuperAdmin()


def change_role(target: StaffAccount, role: str, *, by: StaffAccount, request=None):
    if role not in roles.ROLES:
        raise ApiError("Choose a role.", code="invalid_role")
    if role == target.role:
        return target
    with transaction.atomic():
        _guard(target, by, removing_super_admin=role != roles.SUPER_ADMIN)
        previous = target.role_label
        target.role = role
        target.save(update_fields=["role", "updated_at"])
        record_event(
            "staff.role_changed",
            actor=by.user,
            target=target,
            summary=f"{target.user.full_name}: {previous} → {target.role_label}",
            metadata={"from": previous, "to": target.role_label},
            request=request,
        )
    return target


def deactivate(target: StaffAccount, *, by: StaffAccount, request=None):
    if not target.is_active:
        return target
    with transaction.atomic():
        _guard(target, by, removing_super_admin=True)
        target.is_active = False
        target.save(update_fields=["is_active", "updated_at"])
        end_all_sessions(target)
        record_event(
            "staff.deactivated",
            actor=by.user,
            target=target,
            summary=f"Removed console access for {target.user.full_name}; signed out everywhere",
            request=request,
        )
    return target


def reactivate(target: StaffAccount, *, by: StaffAccount, request=None):
    if target.is_active:
        return target
    if target.pk == by.pk:
        raise CannotChangeSelf()
    target.is_active = True
    target.failed_sign_ins = 0
    target.locked_until = None
    target.save(update_fields=["is_active", "failed_sign_ins", "locked_until", "updated_at"])
    record_event(
        "staff.reactivated",
        actor=by.user,
        target=target,
        summary=f"Restored console access for {target.user.full_name}",
        request=request,
    )
    return target


def unlock(target: StaffAccount, *, by: StaffAccount | None, request=None):
    target.failed_sign_ins = 0
    target.locked_until = None
    target.save(update_fields=["failed_sign_ins", "locked_until", "updated_at"])
    record_event(
        "staff.unlocked",
        actor=by.user if by else None,
        actor_label="" if by else "Command line",
        target=target,
        summary=f"Unlocked {target.user.full_name}",
        request=request,
    )
    return target


def mark_requests_seen(account: StaffAccount) -> None:
    StaffAccount.objects.filter(pk=account.pk).update(requests_seen_at=timezone.now())

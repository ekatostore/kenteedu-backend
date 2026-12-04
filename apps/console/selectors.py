"""Read-only queries about staff, shared by other apps."""

import uuid

from django.db.models import QuerySet

from . import roles
from .models import StaffAccount


def staff_with_permission(permission: str) -> QuerySet[StaffAccount]:
    """Active staff (who can sign in) whose role includes the permission."""
    return (
        StaffAccount.objects.select_related("user")
        .filter(
            role__in=roles.roles_with(permission),
            is_active=True,
            user__is_active=True,
            totp_confirmed_at__isnull=False,
        )
        .order_by("user__full_name")
    )


def staff_member(public_id, *, permission: str | None = None) -> StaffAccount | None:
    try:
        public_id = uuid.UUID(str(public_id))
    except ValueError:
        return None
    account = (
        StaffAccount.objects.select_related("user")
        .filter(public_id=public_id, is_active=True, user__is_active=True)
        .first()
    )
    if account is None or (permission and not account.has_permission(permission)):
        return None
    return account

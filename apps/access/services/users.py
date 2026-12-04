"""Settings → Users (screen 03): the list, its figures, and what admins can do to an
account. Guard rails:

- Nobody suspends themselves or changes their own role.
- Only a Super Admin acts on a Super Admin (or makes someone one).
- The last active Super Admin or School Admin can't be suspended or demoted.
"""

from datetime import timedelta

from django.db.models import Count, Q
from django.utils import timezone

from apps.audit.services import record_event
from apps.core.errors import ApiError
from apps.school.models import SchoolInvitation
from apps.tenancy.context import atomic

from .. import permissions as catalogue
from ..models import Role, SchoolAccount
from . import invitations, reset, sessions


class NotAllowed(ApiError):
    status_code = 403
    default_code = "not_allowed"


def accounts():
    # KenteEdu support's view-only account (apps.support) is never one of the school's users.
    return SchoolAccount.objects.select_related("user", "role").exclude(
        role__key=catalogue.SUPPORT_ROLE
    )


def search(params) -> object:
    queryset = accounts()
    text = (params.get("q") or "").strip()
    if text:
        from apps.core.ghana import to_e164_ghana_phone

        phone = to_e164_ghana_phone(text)
        condition = Q(user__full_name__icontains=text) | Q(user__email__icontains=text)
        if phone:
            condition |= Q(user__phone=phone)
        queryset = queryset.filter(condition)
    if params.get("role"):
        queryset = queryset.filter(role__key=params["role"])
    if params.get("status") in SchoolAccount.Status.values:
        queryset = queryset.filter(status=params["status"])
    if params.get("two_step") in {"on", "off"}:
        on = Q(two_step_method=SchoolAccount.TwoStep.SMS) | Q(
            two_step_method=SchoolAccount.TwoStep.AUTHENTICATOR, totp_confirmed_at__isnull=False
        )
        queryset = queryset.filter(on) if params["two_step"] == "on" else queryset.exclude(on)
    return queryset.order_by("user__full_name")


def stats() -> dict:
    """The four figures at the top of screen 03."""
    week_ago = timezone.now() - timedelta(days=7)
    live = SchoolAccount.objects.exclude(status=SchoolAccount.Status.SUSPENDED).exclude(
        role__key=catalogue.SUPPORT_ROLE
    )
    figures = live.aggregate(
        users=Count("id"),
        active_this_week=Count("id", filter=Q(last_active_at__gte=week_ago)),
        staff=Count("id", filter=Q(role__kind="staff", status=SchoolAccount.Status.ACTIVE)),
        staff_two_step=Count(
            "id",
            filter=Q(role__kind="staff", status=SchoolAccount.Status.ACTIVE)
            & (
                Q(two_step_method=SchoolAccount.TwoStep.SMS)
                | Q(
                    two_step_method=SchoolAccount.TwoStep.AUTHENTICATOR,
                    totp_confirmed_at__isnull=False,
                )
            ),
        ),
    )
    pending = (
        SchoolInvitation.objects.filter(
            account__status=SchoolAccount.Status.INVITED,
            accepted_at__isnull=True,
            revoked_at__isnull=True,
        )
        .values("account")
        .distinct()
        .count()
    )
    staff = figures.pop("staff")
    two_step = figures.pop("staff_two_step")
    return {
        **figures,
        "pending_invites": pending,
        "two_step_percent": round(100 * two_step / staff) if staff else 0,
    }


# --- guards -----------------------------------------------------------------------------------


def actor_account(user) -> SchoolAccount | None:
    return accounts().filter(user=user).first()


def _guard(by: SchoolAccount, target: SchoolAccount, *, what: str) -> None:
    if target.role.key == "super_admin" and by.role.key != "super_admin":
        raise NotAllowed(f"Only a Super Admin can {what} a Super Admin.")


def _would_leave_no_admin(target: SchoolAccount) -> bool:
    if target.role.key not in catalogue.ADMIN_ROLE_KEYS or target.status != "active":
        return False
    others = SchoolAccount.objects.filter(
        role__key__in=catalogue.ADMIN_ROLE_KEYS, status=SchoolAccount.Status.ACTIVE
    ).exclude(pk=target.pk)
    return not others.exists()


# --- actions ----------------------------------------------------------------------------------


def change_role(target: SchoolAccount, role: Role, *, by: SchoolAccount, request=None) -> None:
    if target.pk == by.pk:
        raise NotAllowed("You can’t change your own role. Ask another admin.")
    _guard(by, target, what="change the role of")
    if role.key == "super_admin" and by.role.key != "super_admin":
        raise NotAllowed("Only a Super Admin can make someone a Super Admin.")
    if role.pk == target.role_id:
        return
    if role.key not in catalogue.ADMIN_ROLE_KEYS and _would_leave_no_admin(target):
        raise NotAllowed("The school needs at least one active admin.")
    old = target.role.name
    with atomic():
        SchoolAccount.objects.filter(pk=target.pk).update(role=role)
        sessions.end_all_sessions(target)  # new permissions apply from their next sign-in
        record_event(
            "access.role_changed",
            actor=by.user,
            target=target,
            summary=f"{target.user.full_name}: {old} → {role.name}",
            request=request,
        )


def suspend(target: SchoolAccount, *, by: SchoolAccount, reason: str = "", request=None) -> None:
    if target.pk == by.pk:
        raise NotAllowed("You can’t suspend yourself.")
    _guard(by, target, what="suspend")
    if target.status == SchoolAccount.Status.SUSPENDED:
        return
    if _would_leave_no_admin(target):
        raise NotAllowed("The school needs at least one active admin.")
    with atomic():
        SchoolAccount.objects.filter(pk=target.pk).update(
            status=SchoolAccount.Status.SUSPENDED,
            suspended_at=timezone.now(),
            suspension_reason=reason.strip()[:200],
        )
        invitations.revoke_all(target)
        sessions.end_all_sessions(target)
        record_event(
            "access.user_suspended",
            actor=by.user,
            target=target,
            summary=target.user.full_name + (f" · {reason.strip()}" if reason.strip() else ""),
            request=request,
        )


def reactivate(target: SchoolAccount, *, by: SchoolAccount, request=None) -> None:
    _guard(by, target, what="reactivate")
    if target.status != SchoolAccount.Status.SUSPENDED:
        return
    status = (
        SchoolAccount.Status.ACTIVE
        if target.user.has_usable_password()
        else SchoolAccount.Status.INVITED
    )
    with atomic():
        SchoolAccount.objects.filter(pk=target.pk).update(
            status=status, suspended_at=None, suspension_reason=""
        )
        record_event(
            "access.user_reactivated",
            actor=by.user,
            target=target,
            summary=target.user.full_name,
            request=request,
        )


def reset_two_step(target: SchoolAccount, *, by: SchoolAccount, request=None) -> None:
    """For a lost phone: their next sign-in uses SMS again (or asks them to set it up)."""
    _guard(by, target, what="reset two-step verification for")
    with atomic():
        SchoolAccount.objects.filter(pk=target.pk).update(
            two_step_method=SchoolAccount.TwoStep.OFF,
            totp_secret="",
            totp_confirmed_at=None,
            totp_last_step=None,
        )
        target.refresh_from_db()
        sessions.end_all_sessions(target)
        record_event(
            "access.two_step_reset",
            actor=by.user,
            target=target,
            summary=target.user.full_name,
            request=request,
        )


def send_password_reset(school, target: SchoolAccount, *, by: SchoolAccount, request=None) -> str:
    _guard(by, target, what="reset the password of")
    return reset.send_for_admin(school, target, by=by.user, request=request)


BULK_ACTIONS = ("suspend", "reactivate", "reset_password", "resend_invitation")


def bulk(school, action: str, targets: list[SchoolAccount], *, by: SchoolAccount, request=None):
    """Each account separately: one that can't be done doesn't stop the others."""
    results = []
    for target in targets:
        try:
            if action == "suspend":
                suspend(target, by=by, request=request)
            elif action == "reactivate":
                reactivate(target, by=by, request=request)
            elif action == "reset_password":
                send_password_reset(school, target, by=by, request=request)
            elif action == "resend_invitation":
                invitations.resend(school, target, by=by.user, request=request)
            results.append({"id": str(target.public_id), "ok": True})
        except ApiError as error:
            results.append({"id": str(target.public_id), "ok": False, "error": str(error.detail)})
    return results

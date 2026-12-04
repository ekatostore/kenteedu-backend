"""Support sign-in: asking, approving, opening the school, checking and ending.

The support person works in the school's own database as a hidden account (role
`kenteedu_support`: view on every module, no create/edit/delete/export, kind "support" so
no list of staff, announcement or notification picks it up). The account is only alive
during a session: it's soft-deleted when the session ends, so nothing in the school lists it
and it can't be signed in to. Every request checks the session is still open
(access.authentication), and anything but reading is refused (`support_view_only`).
"""

import logging
import secrets
from datetime import timedelta

from django.core import signing
from django.core.cache import cache
from django.utils import timezone

from apps.audit.services import record_event
from apps.core.errors import ApiError, Conflict, NotFoundError

from .models import SupportSession

logger = logging.getLogger(__name__)
REQUEST_MINUTES = 120  # a request the school doesn't answer lapses
WINDOW_MINUTES = 60  # an approval is good for an hour
TICKET_SALT = "support.enter"
TICKET_SECONDS = 120
SESSION_KEY = "kenteedu_support_session"
CHECK_SECONDS = 20
S = SupportSession.Status
OPEN = (S.REQUESTED, S.APPROVED, S.ACTIVE)


def support_role_key() -> str:
    from apps.access.permissions import SUPPORT_ROLE

    return SUPPORT_ROLE


def policy() -> dict:
    from apps.console.models import PlatformSettings

    found = PlatformSettings.load()
    return {
        "needs_approval": found.support_sign_in_requires_school_approval,
        "super_admin_only": found.support_sign_in_super_admin_only,
    }


def may_request(staff) -> bool:
    from apps.console import roles

    if not staff.has_permission(roles.SUPPORT_SIGN_IN):
        return False
    return not policy()["super_admin_only"] or staff.role == roles.SUPER_ADMIN


def _platform_audit(action: str, session: SupportSession, *, summary: str, actor=None, label=""):
    from apps.tenancy.context import use_platform_database

    with use_platform_database():
        record_event(
            action, target=session.school, actor=actor, actor_label=label, summary=summary[:300]
        )


def _staff_name(session: SupportSession) -> str:
    """KenteEdu's staff and their users are in the platform database, also when the school
    approves a request inside its own request."""
    from apps.tenancy.context import use_platform_database

    with use_platform_database():
        return session.staff.user.full_name


# --- tidying ------------------------------------------------------------------------------------


def tidy(sessions=None, *, now=None) -> int:
    """Lapse unanswered requests and finished windows. Returns how many changed."""
    now = now or timezone.now()
    queryset = sessions if sessions is not None else SupportSession.objects.all()
    lapsed = queryset.filter(status=S.REQUESTED, request_expires_at__lte=now).update(
        status=S.EXPIRED, ended_at=now
    )
    done = list(queryset.filter(status__in=(S.APPROVED, S.ACTIVE), expires_at__lte=now))
    for session in done:
        session.status, session.ended_at = S.EXPIRED, now
        session.save(update_fields=["status", "ended_at", "updated_at"])
        close_account(session)
    return lapsed + len(done)


# --- the console asks ---------------------------------------------------------------------------


def request_access(school, staff, reason: str, *, request=None) -> SupportSession:
    if not may_request(staff):
        raise ApiError(
            "Your role can’t sign in to schools as support.", code="permission_denied", status=403
        )
    if not school.is_servable:
        raise Conflict("This school can’t be opened just now.", code="school_unavailable")
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise ApiError(
            "Say why you need to look (the school sees it).",
            code="invalid",
            extra={"reason": ["Add a reason."]},
        )
    if len(reason) > 300:
        raise ApiError(
            "Keep the reason under 300 characters.", code="invalid", extra={"reason": ["Shorter."]}
        )
    tidy(SupportSession.objects.filter(school=school))
    existing = (
        SupportSession.objects.filter(school=school, staff=staff, status__in=OPEN)
        .order_by("-created_at")
        .first()
    )
    if existing is not None:
        return existing
    now = timezone.now()
    needs = policy()["needs_approval"]
    session = SupportSession.objects.create(
        school=school,
        staff=staff,
        reason=reason,
        created_by=staff.user,
        request_expires_at=now + timedelta(minutes=REQUEST_MINUTES),
        status=S.REQUESTED if needs else S.APPROVED,
        approved_at=None if needs else now,
        approved_by_name="" if needs else "No approval needed (platform setting)",
        expires_at=None if needs else now + timedelta(minutes=WINDOW_MINUTES),
    )
    record_event(
        "support.requested",
        target=school,
        actor=staff.user,
        summary=f"{reason}{' · approved by the platform setting' if not needs else ''}",
        request=request,
    )
    if needs:
        _ask_school(session)
    return session


def _school_admins():
    from apps.access.models import SchoolAccount
    from apps.access.permissions import ADMIN_ROLE_KEYS

    return list(
        SchoolAccount.objects.select_related("user", "role").filter(
            role__key__in=ADMIN_ROLE_KEYS, status=SchoolAccount.Status.ACTIVE
        )
    )


def _ask_school(session: SupportSession) -> None:
    from apps.communication.services import notify as notifier
    from apps.notifications.events import SUPPORT_REQUEST
    from apps.tenancy.scope import school_scope

    try:
        with school_scope(session.school_id) as school:
            admins = _school_admins()
            if admins:
                notifier.notify(
                    school,
                    SUPPORT_REQUEST,
                    accounts=admins,
                    title=f"KenteEdu support asks to view your school · {_staff_name(session)}",
                    body=(
                        f"{_staff_name(session)} from KenteEdu support asks to look around your "
                        f"school (view only, for up to an hour). Reason: {session.reason}. "
                        "Approve or decline in Settings → Support access."
                    ),
                    link="/settings/support-access",
                    dedupe=f"support:{session.public_id.hex}",
                    email=(
                        f"KenteEdu support asks to view {school.name}",
                        f"{_staff_name(session)} from KenteEdu support asks to look around "
                        f"{school.name} in the school app (view only, for up to an hour).\n\n"
                        f"Reason: {session.reason}\n\nApprove or decline it in the school app: "
                        "Settings → Support access. Nobody from KenteEdu can see your school "
                        "until a School Admin approves.",
                    ),
                )
    except Exception:  # the request stands; the school can still find it in Settings
        logger.exception("Couldn’t tell school %s about support request", session.school_id)


# --- the school answers (in the school's request) --------------------------------------------


def for_school(school_pk: int):
    return SupportSession.objects.select_related("staff__user").filter(school_id=school_pk)


def find_for_school(school_pk: int, session_id) -> SupportSession:
    found = for_school(school_pk).filter(public_id=session_id).first()
    if found is None:
        raise NotFoundError("We couldn’t find that support request.")
    return found


def approve(session: SupportSession, *, account, request=None) -> SupportSession:
    tidy(SupportSession.objects.filter(pk=session.pk))
    session.refresh_from_db()
    if session.status != S.REQUESTED:
        raise Conflict("This request has already been answered or has lapsed.", code="answered")
    now = timezone.now()
    session.status, session.approved_at = S.APPROVED, now
    session.approved_by_name = account.user.full_name
    session.expires_at = now + timedelta(minutes=WINDOW_MINUTES)
    session.save()
    record_event(
        "support.approved",
        target=account,
        actor=account.user,
        summary=f"{_staff_name(session)} · {session.reason}",
        request=request,
    )
    _platform_audit(
        "support.approved",
        session,
        label=f"{account.user.full_name} ({session.school.name})",
        summary=f"For {_staff_name(session)}, until {timezone.localtime(session.expires_at):%H:%M}",
    )
    return session


def decline(session: SupportSession, *, account, note: str = "", request=None) -> SupportSession:
    if session.status != S.REQUESTED:
        raise Conflict("This request has already been answered or has lapsed.", code="answered")
    session.status, session.ended_at = S.DECLINED, timezone.now()
    session.ended_by_name = account.user.full_name
    session.decline_note = (note or "").strip()[:300]
    session.save()
    record_event(
        "support.declined",
        target=account,
        actor=account.user,
        summary=" · ".join(part for part in (_staff_name(session), session.decline_note) if part),
        request=request,
    )
    _platform_audit(
        "support.declined",
        session,
        label=f"{account.user.full_name} ({session.school.name})",
        summary=f"For {_staff_name(session)}",
    )
    return session


def end(session: SupportSession, *, by_name: str, actor=None, request=None) -> SupportSession:
    """Ends an approved or open session (the school, the console, or signing out)."""
    if session.status not in (S.APPROVED, S.ACTIVE, S.REQUESTED):
        return session
    session.status, session.ended_at, session.ended_by_name = S.ENDED, timezone.now(), by_name
    session.save()
    close_account(session)
    cache.delete(_check_key(session.pk))
    _platform_audit(
        "support.ended", session, actor=actor, label=by_name, summary=f"Ended by {by_name}"
    )
    return session


def close_account(session: SupportSession) -> None:
    """Sign the support account out of the school and hide it again."""
    if not session.school_account_id:
        return
    from apps.access.models import SchoolAccount
    from apps.access.services import sessions
    from apps.tenancy.scope import school_scope

    still_used = (
        SupportSession.objects.filter(
            school_id=session.school_id,
            school_account_id=session.school_account_id,
            status__in=(S.ACTIVE, S.APPROVED),
        )
        .exclude(pk=session.pk)
        .exists()
    )
    try:
        with school_scope(session.school_id):
            account = SchoolAccount.all_objects.filter(pk=session.school_account_id).first()
            if account is None:
                return
            sessions.end_all_sessions(account)
            if not still_used and account.deleted_at is None:
                account.deleted_at = timezone.now()
                account.save(update_fields=["deleted_at", "updated_at"])
    except Exception:
        logger.exception("Couldn’t close support account for session %s", session.pk)


# --- opening the school ----------------------------------------------------------------------


def open_url(session: SupportSession, staff) -> str:
    from apps.access.services.common import school_url

    tidy(SupportSession.objects.filter(pk=session.pk))
    session.refresh_from_db()
    if session.staff_id != staff.pk:
        raise ApiError(
            "Only the person who asked can open it.", code="permission_denied", status=403
        )
    if session.status not in (S.APPROVED, S.ACTIVE):
        raise Conflict("This support access isn’t approved (or has ended).", code="not_approved")
    if not session.school.is_servable:
        raise Conflict("This school can’t be opened just now.", code="school_unavailable")
    ticket = signing.dumps(
        {"p": session.pk, "s": session.school_id, "n": secrets.token_urlsafe(12)},
        salt=TICKET_SALT,
        compress=True,
    )
    return school_url(session.school, f"/support/enter?ticket={ticket}")


def _support_role():
    """The hidden role: view on every module. Soft-deleted, so Roles & permissions, the
    recycle bin and every role list leave it out; accounts still point at it."""
    from apps.access import permissions as catalogue
    from apps.access.models import Role

    permissions = {
        module.key: [catalogue.VIEW]
        for module in catalogue.MODULES
        if catalogue.VIEW in module.actions
    }
    role = Role.all_objects.filter(key=support_role_key()).first()
    if role is None:
        role = Role.all_objects.create(
            key=support_role_key(),
            name="KenteEdu support (view only)",
            description="KenteEdu’s support staff, while a School Admin allows it.",
            permissions=permissions,
            data_scope="all",
            kind="support",
            is_protected=True,
            position=999,
            offered=list(catalogue.ADDED_LATER),
            deleted_at=timezone.now(),
        )
    elif role.permissions != permissions or role.deleted_at is None:
        role.permissions = permissions
        role.deleted_at = role.deleted_at or timezone.now()
        role.save(update_fields=["permissions", "deleted_at", "updated_at"])
    return role


def _support_account(session: SupportSession):
    from apps.access.models import SchoolAccount
    from apps.accounts.models import User

    staff = session.staff
    email = f"kenteedu-support-{staff.public_id.hex[:16]}@support.invalid"
    name = f"{staff.user.full_name} (KenteEdu support)"[:150]
    user = User.objects.filter(email=email).first()
    if user is None:
        user = User.objects.create_user(email, None, full_name=name)
    elif user.full_name != name:
        user.full_name = name
        user.save(update_fields=["full_name"])
    account = SchoolAccount.all_objects.filter(user=user).first()
    role = _support_role()
    if account is None:
        account = SchoolAccount.objects.create(user=user, role=role, status="active")
    else:
        account.role, account.status, account.deleted_at = role, "active", None
        account.save(update_fields=["role", "status", "deleted_at", "updated_at"])
    return account


def enter(request, school, ticket: str):
    """The school app's /support/enter page hands the ticket here. Signs the browser in."""
    from apps.access.services import sessions
    from apps.communication.services import notify as notifier
    from apps.notifications.events import SUPPORT_VISIT

    try:
        data = signing.loads(ticket or "", salt=TICKET_SALT, max_age=TICKET_SECONDS)
    except signing.BadSignature:
        data = None
    if (
        not data
        or data.get("s") != school.pk
        or not cache.add(f"support:ticket:{data.get('n')}", 1, TICKET_SECONDS * 2)
    ):
        raise ApiError(
            "This support link has expired or was already used. Open the school again from the "
            "console.",
            code="invalid_support_link",
        )
    session = (
        SupportSession.objects.select_related("staff__user", "school")
        .filter(pk=data.get("p"), school_id=school.pk)
        .first()
    )
    now = timezone.now()
    if (
        session is None
        or session.status not in (S.APPROVED, S.ACTIVE)
        or session.expires_at is None
        or session.expires_at <= now
        or not may_request(session.staff)
    ):
        raise ApiError("This support access has ended.", code="invalid_support_link")
    account = _support_account(session)
    sessions.start(request, account, method="support", remember=False)
    django_request = getattr(request, "_request", request)
    django_request.session.set_expiry(max(int((session.expires_at - now).total_seconds()), 60))
    django_request.session[SESSION_KEY] = session.pk
    django_request.session.save()
    first = session.started_at is None
    session.status, session.school_account_id = S.ACTIVE, account.pk
    session.started_at = session.started_at or now
    session.save()
    record_event(
        "support.signed_in",
        actor=account.user,
        target=account,
        summary=f"{_staff_name(session)} · {session.reason}",
        request=django_request,
    )
    if first:
        _platform_audit(
            "support.signed_in",
            session,
            actor=None,
            label=_staff_name(session),
            summary=session.reason,
        )
        admins = _school_admins()
        if admins:
            until = timezone.localtime(session.expires_at)
            notifier.notify(
                school,
                SUPPORT_VISIT,
                accounts=admins,
                title=f"KenteEdu support is viewing your school · {_staff_name(session)}",
                body=(
                    f"View only, until {until:%H:%M}. End it any time in Settings → Support access."
                ),
                link="/settings/support-access",
                dedupe=f"support-visit:{session.public_id.hex}",
            )
    return account


# --- every request -----------------------------------------------------------------------------


def _check_key(pk) -> str:
    return f"support:check:{pk}"


def still_open(django_request) -> bool:
    """For a support account's request: is its session still open?"""
    pk = django_request.session.get(SESSION_KEY)
    if not pk:
        return False
    found = cache.get(_check_key(pk))
    if found is None:
        row = SupportSession.objects.filter(pk=pk).values("status", "expires_at").first() or {}
        until = row.get("expires_at")
        found = (row.get("status", ""), until.timestamp() if until else 0)
        cache.set(_check_key(pk), found, CHECK_SECONDS)
    status, until = found
    return status == S.ACTIVE and until > timezone.now().timestamp()


def current(django_request) -> SupportSession | None:
    pk = django_request.session.get(SESSION_KEY)
    return (
        SupportSession.objects.select_related("staff__user").filter(pk=pk).first() if pk else None
    )


def left(pk) -> None:
    """The support person signed out of the school."""
    session = SupportSession.objects.select_related("staff__user", "school").filter(pk=pk).first()
    if session is not None and session.status == S.ACTIVE:
        end(session, by_name=_staff_name(session))


def info(django_request) -> dict | None:
    """What /me says to a support account: the banner across the top."""
    session = current(django_request)
    if session is None:
        return None
    return {
        "staff_name": _staff_name(session),
        "reason": session.reason,
        "expires_at": session.expires_at.isoformat() if session.expires_at else None,
    }


# --- lists ---------------------------------------------------------------------------------------


def session_data(session: SupportSession) -> dict:
    def iso(value):
        return value.isoformat() if value else None

    return {
        "id": str(session.public_id),
        "staff_name": _staff_name(session),
        "reason": session.reason,
        "status": session.status,
        "status_label": session.get_status_display(),
        "requested_at": iso(session.created_at),
        "request_expires_at": iso(session.request_expires_at),
        "approved_at": iso(session.approved_at),
        "approved_by": session.approved_by_name,
        "expires_at": iso(session.expires_at),
        "started_at": iso(session.started_at),
        "ended_at": iso(session.ended_at),
        "ended_by": session.ended_by_name,
        "decline_note": session.decline_note,
    }

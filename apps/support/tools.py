"""The console's other support tools for one school: its admins (and resetting a password),
and the Usage card. Each reads the school's own database."""

from datetime import timedelta
from types import SimpleNamespace

from django.core.cache import cache
from django.db import connections
from django.db.models import Count, Q, Sum
from django.utils import timezone

from apps.audit.services import record_event
from apps.core.errors import ApiError, NotFoundError
from apps.core.ghana import format_ghana_phone
from apps.tenancy.context import atomic, use_platform_database
from apps.tenancy.scope import school_scope

USAGE_SECONDS = 600


def _admins():
    from apps.access.models import SchoolAccount
    from apps.access.permissions import ADMIN_ROLE_KEYS

    return (
        SchoolAccount.objects.select_related("user", "role")
        .filter(role__key__in=ADMIN_ROLE_KEYS)
        .exclude(status=SchoolAccount.Status.SUSPENDED)
        .order_by("role__position", "user__full_name")
    )


def school_admins(school) -> list[dict]:
    from apps.access.services.security import two_step_state

    with school_scope(school.pk):
        return [
            {
                "id": str(account.public_id),
                "full_name": account.user.full_name,
                "email": account.user.email or "",
                "phone": format_ghana_phone(account.user.phone) if account.user.phone else "",
                "role": account.role.name,
                "status": account.status,
                "last_active_at": account.last_active_at.isoformat()
                if account.last_active_at
                else None,
                "two_step": two_step_state(account).get("enabled", False),
            }
            for account in _admins()
        ]


def reset_admin_password(school, account_id, *, staff, request=None) -> list[str]:
    """A reset link by email and SMS (whichever they have), and every session ended, so
    whoever is using the account now is signed out. KenteEdu never sees a password."""
    from apps.access.services import reset, sessions
    from apps.access.services.common import queue_sms, school_url
    from apps.core.tokens import hash_token

    name = staff.user.full_name
    with school_scope(school.pk) as found:
        account = _admins().filter(public_id=account_id).first()
        if account is None:
            raise NotFoundError("That isn’t one of the school’s admins.")
        if account.status != "active":
            raise ApiError(
                f"{account.user.full_name} hasn’t joined yet. Their invitation is the way in.",
                code="not_joined",
            )
        if not (account.user.email or account.user.phone):
            raise ApiError("This admin has no email or phone number.", code="no_contact")
        sent = []
        with atomic():
            token = reset._new_link(account, minutes=reset.LINK_MINUTES)
            if account.user.email:
                reset._email_link(
                    found, account, token, by=SimpleNamespace(full_name="KenteEdu support")
                )
                sent.append("email")
            if account.user.phone:
                link = school_url(found, f"/reset-password?token={token}")
                queue_sms(
                    found,
                    to=account.user.phone,
                    message=(
                        f"{found.name}: KenteEdu support sent you a link to set a new password "
                        f"(expires in {reset.LINK_MINUTES} minutes): {link}"
                    ),
                    purpose="access.password_reset",
                    key=f"reset:{hash_token(token)[:24]}:sms",
                )
                sent.append("SMS")
            sessions.end_all_sessions(account)
            record_event(
                "access.password_reset_sent",
                actor_label=f"KenteEdu support ({name})",
                target=account,
                summary=f"To {account.user.full_name} by {' and '.join(sent)} · signed out",
            )
        label = account.user.full_name
    with use_platform_database():
        record_event(
            "support.admin_password_reset",
            target=school,
            actor=staff.user,
            summary=f"{label} · link by {' and '.join(sent)}",
            request=request,
        )
    return sent


# --- usage ---------------------------------------------------------------------------------------


def _database_bytes(alias: str) -> int | None:
    try:
        with connections[alias].cursor() as cursor:
            cursor.execute("SELECT pg_database_size(current_database())")
            return int(cursor.fetchone()[0])
    except Exception:
        return None


def _storage() -> dict:
    from apps.communication.models import Attachment
    from apps.documents.models import Document
    from apps.newsletters.models import NewsletterImage
    from apps.people.models import Staff, Student

    photos = (
        Student.all_objects.exclude(photo_key="").count()
        + Staff.all_objects.exclude(photo_key="").count()
    )
    documents = Document.all_objects.aggregate(n=Count("id"), size=Sum("size"))
    pictures = NewsletterImage.objects.aggregate(n=Count("id"), size=Sum("size"))
    attachments = Attachment.objects.aggregate(n=Count("id"), size=Sum("size"))
    return {
        "documents": {"count": documents["n"], "bytes": documents["size"] or 0},
        "newsletter_pictures": {"count": pictures["n"], "bytes": pictures["size"] or 0},
        "attachments": {"count": attachments["n"], "bytes": attachments["size"] or 0},
        "photos": {"count": photos, "bytes": None},  # about 40 KB each; sizes aren't kept
    }


def _accounts() -> dict:
    from apps.access.models import SchoolAccount
    from apps.access.permissions import SUPPORT_ROLE

    month_ago = timezone.now() - timedelta(days=30)
    rows = (
        SchoolAccount.objects.exclude(role__key=SUPPORT_ROLE)
        .values("role__kind")
        .annotate(
            active=Count("id", filter=Q(status="active")),
            invited=Count("id", filter=Q(status="invited")),
            suspended=Count("id", filter=Q(status="suspended")),
            recent=Count("id", filter=Q(status="active", last_active_at__gte=month_ago)),
        )
    )
    found = {
        kind: {"active": 0, "invited": 0, "suspended": 0, "used_last_30_days": 0}
        for kind in ("staff", "parent", "student")
    }
    for row in rows:
        kind = row["role__kind"]
        if kind in found:
            found[kind] = {
                "active": row["active"],
                "invited": row["invited"],
                "suspended": row["suspended"],
                "used_last_30_days": row["recent"],
            }
    return found


def usage(school, *, fresh: bool = False) -> dict:
    from apps.billing.services import school as billing
    from apps.people.models import Student
    from apps.tenancy.naming import connection_alias

    key = f"support:usage:{school.pk}"
    found = None if fresh else cache.get(key)
    if found is not None:
        return found
    subscription = billing._subscription(school)
    sms = billing._sms(subscription) if subscription else None
    with school_scope(school.pk):
        students = Student.objects.filter(status=Student.Status.ACTIVE).count()
        storage = _storage()
        accounts = _accounts()
        database = _database_bytes(connection_alias(school.pk))
    billed = subscription.students_billed if subscription else 0
    found = {
        "checked_at": timezone.now().isoformat(),
        "sms": {
            "used": sms["used"],
            "allowance": sms["allowance"],
            "left": sms["left"],
            "since": sms["since"].isoformat(),
            "until": sms["until"].isoformat(),
        }
        if sms
        else None,
        "storage": {**storage, "database_bytes": database},
        "accounts": accounts,
        "students": {
            "active": students,
            "billed": billed,
            "estimated": subscription.estimated_students if subscription else 0,
            "over_billed_by": max(students - billed, 0) if billed else 0,
        },
    }
    cache.set(key, found, USAGE_SECONDS)
    return found

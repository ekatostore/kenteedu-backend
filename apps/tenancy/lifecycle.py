"""Suspending and reactivating a school (screen 15)."""

from django.contrib.sessions.models import Session
from django.db import transaction
from django.utils import timezone

from apps.audit.services import record_event
from apps.core.errors import ApiError

from . import databases, statuses
from .models import School

REASONS = {
    "unpaid": "Unpaid subscription",
    "school_requested": "School requested it",
    "terms_breach": "Terms of service breach",
    "other": "Other",
}


def suspend(
    school: School, *, reason: str, message: str, until=None, by, notify: bool, request=None
) -> School:
    if school.status not in statuses.SUSPENDABLE:
        raise ApiError(
            f"A school that is {statuses.label(school.status)} can’t be suspended.",
            code="invalid_status",
        )
    with transaction.atomic():
        locked = School.objects.select_for_update().get(pk=school.pk)
        locked.status_before_suspension = locked.status
        locked.status = statuses.SUSPENDED
        locked.suspended_at = timezone.now()
        locked.suspended_until = until
        locked.suspension_reason = reason
        locked.suspension_message = message.strip()
        locked.save()
        record_event(
            "school.suspended",
            actor=by.user,
            target=locked,
            summary=f"{REASONS.get(reason, reason)}"
            + (f" · until {until:%d %b %Y}" if until else "")
            + " · everyone signed out",
            request=request,
        )
    signed_out = sign_everyone_out(locked)
    if notify:
        from .tasks import send_suspension_email

        transaction.on_commit(lambda: send_suspension_email.delay(locked.pk))
    locked.signed_out_sessions = signed_out
    return locked


def reactivate(school: School, *, by, request=None) -> School:
    if school.status != statuses.SUSPENDED:
        raise ApiError("Only suspended schools can be reactivated.", code="invalid_status")
    with transaction.atomic():
        locked = School.objects.select_for_update().get(pk=school.pk)
        locked.status = locked.status_before_suspension or statuses.ACTIVE
        locked.status_before_suspension = ""
        locked.suspended_at = None
        locked.suspended_until = None
        locked.suspension_reason = ""
        locked.suspension_message = ""
        locked.save()
        record_event(
            "school.reactivated",
            actor=by.user,
            target=locked,
            summary=f"Back to {statuses.label(locked.status)}",
            request=request,
        )
    return locked


def sign_everyone_out(school: School) -> int:
    """Delete every session in the school's database."""
    if school.database_status == statuses.DB_PENDING:
        return 0
    alias = databases.register(school)
    deleted, _ = Session.objects.using(alias).all().delete()
    return deleted

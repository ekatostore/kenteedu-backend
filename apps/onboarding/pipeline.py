"""Working a join request through the pipeline (screens 11, 12, 16).

Every change locks the request row, checks the move is allowed, and writes an audit event
whose summary becomes the request's "Activity".
"""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.audit.services import record_event
from apps.console import roles
from apps.console.models import StaffAccount
from apps.console.selectors import staff_member
from apps.core.errors import ApiError, Conflict

from . import scheduling, stages
from .models import Demo, OnboardingNote, OnboardingRequest


class StageChanged(Conflict):
    default_code = "stage_changed"
    default_detail = "Someone else moved this request while you were looking at it."


class InvalidTransition(ApiError):
    default_code = "invalid_transition"


class HostUnavailable(Conflict):
    default_code = "host_unavailable"


def _locked(request_obj: OnboardingRequest) -> OnboardingRequest:
    return OnboardingRequest.objects.select_for_update().get(pk=request_obj.pk)


def _move(locked: OnboardingRequest, target: str, *, actor, reason: str = "", request=None):
    previous = locked.status
    locked.status = target
    timestamp_field = stages.TIMESTAMP_FIELDS.get(target)
    fields = ["status", "updated_at"]
    if timestamp_field:
        setattr(locked, timestamp_field, timezone.now())
        fields.append(timestamp_field)
    if target == stages.DECLINED:
        locked.decline_reason = reason
        fields.append("decline_reason")
    locked.save(update_fields=fields)
    summary = f"Moved from {stages.label(previous)} to {stages.label(target)}"
    if reason:
        summary += f" · {reason}"
    record_event(
        "onboarding_request.stage_changed",
        actor=actor,
        target=locked,
        summary=summary,
        metadata={"from": previous, "to": target, "reason": reason},
        request=request,
    )


def change_stage(
    request_obj: OnboardingRequest,
    target: str,
    *,
    by: StaffAccount,
    expected: str | None = None,
    reason: str = "",
    request=None,
) -> OnboardingRequest:
    reason = reason.strip()
    with transaction.atomic():
        locked = _locked(request_obj)
        if expected and locked.status != expected:
            raise StageChanged(
                f"This request is now {stages.label(locked.status)}. Refresh to see the latest.",
                extra={"current_stage": locked.status},
            )
        if not stages.can_move(locked.status, target):
            raise InvalidTransition(
                f"A request that is {stages.label(locked.status)} can’t move to "
                f"{stages.label(target)}.",
                extra={"allowed": stages.next_stages(locked.status)},
            )
        if target == stages.DECLINED and len(reason) < 3:
            raise ApiError("Say why the request is declined.", code="reason_required")
        _move(locked, target, actor=by.user, reason=reason, request=request)
    return locked


def assign(
    request_obj: OnboardingRequest, owner: StaffAccount | None, *, by: StaffAccount, request=None
) -> OnboardingRequest:
    with transaction.atomic():
        locked = _locked(request_obj)
        new_owner = owner.user if owner else None
        if locked.owner_id == (new_owner.pk if new_owner else None):
            return locked
        locked.owner = new_owner
        locked.save(update_fields=["owner", "updated_at"])
        record_event(
            "onboarding_request.assigned",
            actor=by.user,
            target=locked,
            summary=f"Assigned to {new_owner.full_name}" if new_owner else "Unassigned",
            request=request,
        )
    return locked


def owner_from(value, *, by: StaffAccount) -> StaffAccount | None:
    """'me', null, or a staff member's id → the account (who must handle onboarding)."""
    if value in (None, ""):
        return None
    if value == "me":
        return by
    account = staff_member(value, permission=roles.ONBOARDING_MANAGE)
    if account is None:
        raise ApiError("Choose someone on the team who handles onboarding.", code="invalid_owner")
    return account


def add_note(request_obj: OnboardingRequest, body: str, *, by: StaffAccount, request=None):
    body = body.strip()
    if not body:
        raise ApiError("Write a note first.", code="note_empty")
    with transaction.atomic():
        note = OnboardingNote.objects.create(request=request_obj, author=by.user, body=body)
        record_event(
            "onboarding_request.note_added",
            actor=by.user,
            target=request_obj,
            summary=f"Note: {body[:120]}{'…' if len(body) > 120 else ''}",
            request=request,
        )
    return note


def _ghana(day, start) -> datetime:
    return datetime.combine(day, start, tzinfo=ZoneInfo(settings.TIME_ZONE))


def schedule_demo(
    request_obj: OnboardingRequest,
    *,
    by: StaffAccount,
    method: str,
    date,
    start_time,
    duration_minutes: int,
    host: StaffAccount,
    meeting_link: str = "",
    notify_school: bool = True,
    move_to_demo_booked: bool = True,
    request=None,
) -> Demo:
    now = timezone.localtime()
    try:
        scheduling.check_slot(
            day=date,
            start=start_time,
            duration_minutes=duration_minutes,
            today=now.date(),
            now_time=now.time(),
        )
    except scheduling.SlotError as error:
        from rest_framework.exceptions import ValidationError

        raise ValidationError({error.field: [str(error)]}) from error

    starts_at = _ghana(date, start_time)
    slot = scheduling.Slot(starts_at, starts_at + timedelta(minutes=duration_minutes))

    with transaction.atomic():
        locked = _locked(request_obj)
        if locked.status in (stages.DECLINED, stages.SCHOOL_CREATED):
            raise InvalidTransition(
                f"This request is {stages.label(locked.status)}; demos can’t be booked."
            )
        # Bookings for one host happen one at a time (the host's row is the lock), so two
        # people can't give the same host the same slot at the same moment.
        StaffAccount.objects.select_for_update().get(pk=host.pk)
        same_day = list(
            Demo.objects.filter(
                host=host.user,
                status=Demo.Status.SCHEDULED,
                starts_at__gte=slot.starts_at - timedelta(minutes=max(scheduling.DURATIONS)),
                starts_at__lt=slot.ends_at,
            ).select_related("request")
        )
        for other in same_day:
            if scheduling.overlaps(slot, scheduling.Slot(other.starts_at, other.ends_at)):
                local = timezone.localtime(other.starts_at)
                raise HostUnavailable(
                    f"{host.user.full_name} already has a demo with {other.request.school_name} "
                    f"at {local:%H:%M}. Choose another time or host.",
                )

        demo = Demo.objects.create(
            request=locked,
            method=method,
            starts_at=starts_at,
            duration_minutes=duration_minutes,
            host=host.user,
            meeting_link=meeting_link,
            school_notified=notify_school,
            created_by=by.user,
        )
        local = timezone.localtime(starts_at)
        record_event(
            "onboarding_request.demo_scheduled",
            actor=by.user,
            target=locked,
            summary=(
                f"{demo.get_method_display()} on {local:%a} {local.day} {local:%b} at "
                f"{local:%H:%M} ({duration_minutes} min) with {host.user.full_name}"
            ),
            metadata={"demo": str(demo.public_id)},
            request=request,
        )
        if move_to_demo_booked and stages.can_move(locked.status, stages.DEMO_BOOKED):
            _move(locked, stages.DEMO_BOOKED, actor=by.user, request=request)
        if notify_school:
            from .tasks import queue_demo_confirmation

            transaction.on_commit(lambda: queue_demo_confirmation(demo.pk))
    return demo


def cancel_demo(demo: Demo, *, by: StaffAccount, request=None) -> Demo:
    with transaction.atomic():
        locked = Demo.objects.select_for_update().get(pk=demo.pk)
        if locked.status != Demo.Status.SCHEDULED:
            raise ApiError("Only scheduled demos can be cancelled.", code="demo_not_scheduled")
        locked.status = Demo.Status.CANCELLED
        locked.cancelled_at = timezone.now()
        locked.save(update_fields=["status", "cancelled_at", "updated_at"])
        local = timezone.localtime(locked.starts_at)
        record_event(
            "onboarding_request.demo_cancelled",
            actor=by.user,
            target=locked.request,
            summary=f"Cancelled the demo on {local:%a} {local.day} {local:%b} at {local:%H:%M}",
            request=request,
        )
    return locked

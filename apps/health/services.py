"""Health: sick-bay visits, sharing them with parents, and the health alerts list.

Who does what:
- The school nurse and admins (roles that can create health records) record visits and
  change them; they see every visit.
- A class teacher sees the visits of their class's students (when and why, and what
  happened), but not the treatment, medication or notes.
- Parents see their children's visits once shared. A student sent home or referred to a
  hospital is always shared, and the family told (an SMS to the primary guardian if nobody
  can sign in).
- Health alerts: the students someone may see who have allergies or conditions on file.
"""

from datetime import timedelta

from django.utils import timezone

from apps.audit.services import record_event
from apps.campuses.services import limit_students
from apps.core.errors import ApiError
from apps.people.models import Student, StudentHealth
from apps.people.services.scope import students_for, students_led_by
from apps.tenancy.context import atomic

from .models import ClinicVisit

ALWAYS_SHARED = {ClinicVisit.Outcome.SENT_HOME, ClinicVisit.Outcome.REFERRED}
FIELDS = (
    "visited_at",
    "complaint",
    "temperature",
    "treatment",
    "medication",
    "outcome",
    "referred_to",
    "guardian_contacted",
    "notes",
)


def denied(message: str) -> ApiError:
    return ApiError(message, code="permission_denied", status=403)


def _actions(account) -> list[str]:
    return account.permission_map().get("health", [])


def whole(account) -> bool:
    return account.role.data_scope == "all" or account.role.is_system


def records(account) -> bool:
    """The nurse and admins: they record visits and see the treatment."""
    return "create" in _actions(account)


def visible(account):
    queryset = ClinicVisit.objects.select_related("student", "recorded_by__user")
    scope = account.role.data_scope
    if whole(account):
        return limit_students(account, queryset, "student")  # Multi-Campus (G4)
    if scope == "own_classes":
        return queryset.filter(student__in=students_led_by(account))
    if scope == "own_children":
        return queryset.filter(student__in=students_for(account), shared_with_parents=True)
    return queryset.none()


def can_change(account, visit: ClinicVisit) -> bool:
    return "edit" in _actions(account) and (whole(account) or visit.recorded_by_id == account.pk)


def _check(values: dict) -> None:
    when = values.get("visited_at")
    if when and when > timezone.now() + timedelta(minutes=5):
        raise ApiError(
            "A visit can’t be in the future.",
            code="invalid",
            extra={"visited_at": ["Choose now or earlier."]},
        )
    temperature = values.get("temperature")
    if temperature is not None and not 30 <= temperature <= 45:
        raise ApiError(
            "Check the temperature (°C).",
            code="invalid",
            extra={"temperature": ["Between 30 and 45 °C."]},
        )


def record(account, student: Student, values: dict, *, school=None, request=None):
    if not records(account):
        raise denied("The school nurse or an admin records sick-bay visits.")
    if not students_for(account).filter(pk=student.pk).exists():
        raise denied(f"You can’t record a visit for {student.full_name}.")
    _check(values)
    with atomic():
        visit = ClinicVisit(student=student, recorded_by=account)
        for key in FIELDS:
            if key in values:
                setattr(visit, key, values[key])
        visit.visited_at = values.get("visited_at") or timezone.now()
        visit.shared_with_parents = bool(values.get("shared_with_parents"))
        if visit.outcome in ALWAYS_SHARED:
            visit.shared_with_parents = True
        visit.save()
        record_event(
            "health.visit_recorded",
            actor=account.user,
            target=visit,
            summary=f"{student.full_name} · {visit.get_outcome_display()}",
            request=request,
        )
    _tell_family(school, visit)
    return visit


def update(account, visit: ClinicVisit, values: dict, *, school=None, request=None):
    if not can_change(account, visit):
        raise denied("Only the school nurse or an admin can change this visit.")
    _check(values)
    with atomic():
        for key in FIELDS:
            if key in values:
                setattr(visit, key, values[key])
        if "shared_with_parents" in values:
            visit.shared_with_parents = values["shared_with_parents"]
        if visit.outcome in ALWAYS_SHARED:
            visit.shared_with_parents = True
        visit.save()
        record_event(
            "health.visit_updated",
            actor=account.user,
            target=visit,
            summary=f"{visit.student.full_name} · {visit.get_outcome_display()}",
            request=request,
        )
    _tell_family(school, visit)
    return visit


def delete(account, visit: ClinicVisit, *, request=None) -> None:
    if not ("delete" in _actions(account) or can_change(account, visit)):
        raise denied("Only the school nurse or an admin can delete this visit.")
    with atomic():
        visit.delete(by=account.user)
        record_event(
            "health.visit_deleted",
            actor=account.user,
            target=visit,
            summary=visit.student.full_name,
            request=request,
        )


def _when(visit: ClinicVisit) -> str:
    local = timezone.localtime(visit.visited_at)
    return f"{local.day} {local:%b} at {local:%H:%M}"


def _tell_family(school, visit: ClinicVisit) -> None:
    from apps.communication.services import notify as notifier
    from apps.notifications.events import CLINIC_VISIT_SHARED

    if school is None or not visit.shared_with_parents or visit.parents_told_at:
        return
    student = visit.student
    outcome = visit.get_outcome_display()
    body = f"{_when(visit)}: {outcome}."
    if visit.outcome == ClinicVisit.Outcome.REFERRED and visit.referred_to:
        body = f"{_when(visit)}: referred to {visit.referred_to}."
    sms = None
    if visit.outcome in ALWAYS_SHARED:
        sms = (
            f"{school.name}: {student.first_name} visited the sick bay today and was "
            + (
                "sent home."
                if visit.outcome == ClinicVisit.Outcome.SENT_HOME
                else f"referred to {visit.referred_to or 'a hospital or clinic'}."
            )
            + " Please contact the school."
        )
    told = notifier.tell_family(
        school,
        CLINIC_VISIT_SHARED,
        student,
        title=f"Sick bay visit · {student.first_name}",
        body=body,
        link=f"/health/visits/{visit.public_id}",
        dedupe=f"clinic:{visit.public_id}",
        sms_text=sms,
        purpose="health.visit",
    )
    if told:
        ClinicVisit.objects.filter(pk=visit.pk).update(parents_told_at=timezone.now())
        visit.parents_told_at = timezone.now()


def alerts(account, *, class_id: str | None = None) -> list[tuple]:
    """(student, health) for active students in sight with allergies or conditions on file.
    The medical text is encrypted, so it's checked here rather than in the query."""
    students = students_for(account).filter(status=Student.Status.ACTIVE)
    if class_id:
        from apps.academics.services.years import current_year

        students = students.filter(
            enrollments__year=current_year(), enrollments__school_class__public_id=class_id
        )
    found = []
    for health in StudentHealth.objects.select_related("student").filter(student__in=students):
        if (health.allergies or "").strip() or (health.conditions or "").strip():
            found.append((health.student, health))
    found.sort(key=lambda pair: (pair[0].last_name, pair[0].first_name))
    return found

"""Discipline: recording incidents, the action taken, sharing with parents, the incident
types a school uses, and the term's figures.

Who does what:
- Anyone whose role can create discipline records (teachers by default) records an incident
  for students they can see, with a minor action (warning, counselling, detention, work duty).
- The discipline office (whole-school staff whose role can edit discipline: the head, the
  discipline master, admins) sees every record, sets any action (parents called in,
  suspension, exclusion), resolves records, shares them with parents and keeps the types.
- A class teacher sees the records of their class's students; anyone sees what they reported.
- Parents see their children's records once shared. A suspension or exclusion is always
  shared, and the family is told (an SMS to the primary guardian if nobody can sign in).
"""

import uuid
from datetime import date

from django.db.models import Count, Q
from django.utils import timezone

from apps.audit.services import record_event
from apps.campuses.services import limit_students
from apps.core.errors import ApiError, Conflict
from apps.people.services.scope import students_for, students_led_by
from apps.tenancy.context import atomic

from .models import Incident, IncidentType

DEFAULT_TYPES = [
    ("Lateness", "minor"),
    ("Absent without permission", "minor"),
    ("Improper uniform or appearance", "minor"),
    ("Use of a mobile phone", "minor"),
    ("Noise making / disrupting class", "minor"),
    ("Disrespect to staff", "serious"),
    ("Bullying", "serious"),
    ("Fighting", "serious"),
    ("Stealing", "serious"),
    ("Damage to school property", "serious"),
    ("Exam malpractice", "serious"),
    ("Leaving school without permission", "serious"),
    ("Other", "minor"),
]
MINOR_ACTIONS = {
    Incident.Action.NONE,
    Incident.Action.WARNING,
    Incident.Action.COUNSELLING,
    Incident.Action.DETENTION,
    Incident.Action.WORK_DUTY,
}
ALWAYS_SHARED = {Incident.Action.SUSPENSION, Incident.Action.EXCLUSION}
EDITABLE = (
    "incident_type",
    "occurred_on",
    "occurred_at",
    "location",
    "description",
    "action",
    "action_notes",
    "suspended_from",
    "suspended_until",
    "follow_up",
)


def denied(message: str) -> ApiError:
    return ApiError(message, code="permission_denied", status=403)


def short(day: date) -> str:
    return f"{day.day} {day:%b %Y}"


# --- who -------------------------------------------------------------------------------------


def manages(account) -> bool:
    """The discipline office: whole-school staff whose role can edit discipline records."""
    whole = account.role.data_scope == "all" or account.role.is_system
    return whole and "edit" in account.permission_map().get("discipline", [])


def visible(account):
    queryset = Incident.objects.select_related(
        "student", "incident_type", "reported_by__user", "term"
    )
    scope = account.role.data_scope
    if scope == "all" or account.role.is_system:
        # Multi-Campus (G4): the campuses in force (a campus-limited office, or the switcher).
        return limit_students(account, queryset, "student")
    if scope == "own_classes":
        return queryset.filter(Q(student__in=students_led_by(account)) | Q(reported_by=account))
    if scope == "own_children":
        return queryset.filter(student__in=students_for(account), shared_with_parents=True)
    return queryset.none()


def can_change(account, incident: Incident) -> bool:
    if manages(account):
        return True
    return (
        incident.reported_by_id == account.pk
        and incident.status == Incident.Status.OPEN
        and "edit" in account.permission_map().get("discipline", [])
    )


# --- incident types ---------------------------------------------------------------------------


def ensure_types() -> None:
    if not IncidentType.all_objects.exists():
        IncidentType.objects.bulk_create(
            [
                IncidentType(name=name, severity=severity, position=i)
                for i, (name, severity) in enumerate(DEFAULT_TYPES)
            ]
        )


def types(*, include_off: bool = False):
    ensure_types()
    queryset = IncidentType.objects.all()
    return queryset if include_off else queryset.filter(active=True)


def save_type(data: dict, *, kind: IncidentType | None = None, account, request=None):
    if not manages(account):
        raise denied("The discipline office keeps the list of incident types.")
    ensure_types()  # the defaults first, or a type added first would stop them being made
    name = data.get("name", kind.name if kind else "").strip()
    if not name:
        raise ApiError("Give the type a name.", code="invalid", extra={"name": ["Required."]})
    clash = IncidentType.objects.filter(name__iexact=name).exclude(pk=kind.pk if kind else None)
    if clash.exists():
        raise Conflict(f"There’s already a type called {name}.", code="duplicate")
    with atomic():
        kind = kind or IncidentType(position=IncidentType.objects.count())
        kind.name = name
        for field in ("severity", "active", "position"):
            if field in data:
                setattr(kind, field, data[field])
        kind.save()
        record_event(
            "discipline.type_saved",
            actor=account.user,
            target=kind,
            summary=kind.name,
            request=request,
        )
    return kind


def delete_type(kind: IncidentType, *, account, request=None) -> str:
    """Delete an unused type; a type already used is switched off instead."""
    if not manages(account):
        raise denied("The discipline office keeps the list of incident types.")
    with atomic():
        if Incident.all_objects.filter(incident_type=kind).exists():
            kind.active = False
            kind.save(update_fields=["active", "updated_at"])
            outcome = "off"
        else:
            kind.delete(by=account.user)
            outcome = "deleted"
        record_event(
            "discipline.type_deleted",
            actor=account.user,
            target=kind,
            summary=f"{kind.name} · {outcome}",
            request=request,
        )
    return outcome


# --- recording ----------------------------------------------------------------------------------


def _check(account, values: dict, *, incident: Incident | None = None) -> None:
    action = values.get("action", incident.action if incident else Incident.Action.NONE)
    if action not in MINOR_ACTIONS and not manages(account):
        raise denied(
            "Parents called in, suspension and exclusion are set by the discipline office "
            "(the head teacher or an admin)."
        )
    if "shared_with_parents" in values and not manages(account):
        raise denied("The discipline office decides what parents see.")
    occurred = values.get("occurred_on", incident.occurred_on if incident else None)
    if occurred and occurred > timezone.localdate():
        raise ApiError(
            "An incident can’t be in the future.",
            code="invalid",
            extra={"occurred_on": ["Choose today or an earlier day."]},
        )
    if action == Incident.Action.SUSPENSION:
        start = values.get("suspended_from", incident.suspended_from if incident else None)
        end = values.get("suspended_until", incident.suspended_until if incident else None)
        if not start or not end:
            raise ApiError(
                "Give the days of the suspension.",
                code="invalid",
                extra={"suspended_from": ["Required for a suspension."]},
            )
        if end < start:
            raise ApiError(
                "The suspension can’t end before it starts.",
                code="invalid",
                extra={"suspended_until": ["After the first day."]},
            )


def _term_for(day: date):
    from apps.academics.models import Term

    return Term.objects.filter(starts_on__lte=day, ends_on__gte=day).first()


def record(account, students, values: dict, *, school=None, request=None) -> list[Incident]:
    """One record per student (a shared `batch` when there are several)."""
    _check(account, values)
    allowed = set(students_for(account).values_list("pk", flat=True))
    others = [s.full_name for s in students if s.pk not in allowed]
    if others:
        raise denied(f"You can’t record incidents for {', '.join(others)}.")
    batch = uuid.uuid4() if len(students) > 1 else None
    term = _term_for(values["occurred_on"])
    made = []
    with atomic():
        for student in students:
            incident = Incident(
                student=student,
                term=term,
                reported_by=account,
                batch=batch,
                shared_with_parents=bool(values.get("shared_with_parents")),
                **{k: v for k, v in values.items() if k in EDITABLE},
            )
            if incident.action in ALWAYS_SHARED:
                incident.shared_with_parents = True
            incident.save()
            made.append(incident)
            record_event(
                "discipline.recorded",
                actor=account.user,
                target=incident,
                summary=f"{student.full_name} · {incident.incident_type.name}",
                request=request,
            )
    for incident in made:
        _tell_family(school, incident)
    return made


def update(account, incident: Incident, values: dict, *, school=None, request=None) -> Incident:
    if not can_change(account, incident):
        raise denied(
            "Only the discipline office, or the person who reported it while it’s open, can "
            "change this record."
        )
    _check(account, values, incident=incident)
    status = values.get("status")
    if status and status != incident.status and not manages(account):
        raise denied("The discipline office resolves records.")
    with atomic():
        for key in EDITABLE:
            if key in values:
                setattr(incident, key, values[key])
        if "occurred_on" in values:
            incident.term = _term_for(incident.occurred_on)
        if "shared_with_parents" in values:
            incident.shared_with_parents = values["shared_with_parents"]
        if incident.action in ALWAYS_SHARED:
            incident.shared_with_parents = True
        if status:
            incident.status = status
            incident.resolved_at = timezone.now() if status == Incident.Status.RESOLVED else None
        incident.save()
        record_event(
            "discipline.updated",
            actor=account.user,
            target=incident,
            summary=f"{incident.student.full_name} · {incident.get_action_display()}",
            request=request,
        )
    _tell_family(school, incident)
    return incident


def delete(account, incident: Incident, *, request=None) -> None:
    if not manages(account):
        raise denied("The discipline office deletes records.")
    with atomic():
        incident.delete(by=account.user)
        record_event(
            "discipline.deleted",
            actor=account.user,
            target=incident,
            summary=f"{incident.student.full_name} · {incident.incident_type.name}",
            request=request,
        )


def _tell_family(school, incident: Incident) -> None:
    """Once, when a record is first shared: the guardians with an account in the app (and
    an SMS to the primary guardian for a suspension or exclusion)."""
    from apps.communication.services import notify as notifier
    from apps.notifications.events import DISCIPLINE_SHARED

    if school is None or not incident.shared_with_parents or incident.parents_told_at:
        return
    student = incident.student
    action = incident.get_action_display()
    what = f"{incident.incident_type.name} on {short(incident.occurred_on)}"
    body = what if incident.action == Incident.Action.NONE else f"{what}. Action: {action}."
    if incident.action == Incident.Action.SUSPENSION and incident.suspended_from:
        body += f" Suspended {short(incident.suspended_from)} to {short(incident.suspended_until)}."
    sms = None
    if incident.action in ALWAYS_SHARED:
        sms = (
            f"{school.name}: {student.first_name} {student.last_name} — {action.lower()} "
            f"after {incident.incident_type.name.lower()} on {short(incident.occurred_on)}."
        )
        if incident.action == Incident.Action.SUSPENSION and incident.suspended_from:
            sms += f" From {short(incident.suspended_from)} to {short(incident.suspended_until)}."
        sms += " Please contact the school."
    told = notifier.tell_family(
        school,
        DISCIPLINE_SHARED,
        student,
        title=f"Behaviour record · {student.first_name}",
        body=body,
        link=f"/discipline/{incident.public_id}",
        dedupe=f"discipline:{incident.public_id}",
        sms_text=sms,
        purpose="discipline.shared",
    )
    if told:
        Incident.objects.filter(pk=incident.pk).update(parents_told_at=timezone.now())
        incident.parents_told_at = timezone.now()


# --- figures ------------------------------------------------------------------------------------


def summary(queryset) -> dict:
    counts = queryset.aggregate(
        total=Count("pk"),
        open=Count("pk", filter=Q(status=Incident.Status.OPEN)),
        suspensions=Count("pk", filter=Q(action=Incident.Action.SUSPENSION)),
        serious=Count("pk", filter=Q(incident_type__severity=IncidentType.Severity.SERIOUS)),
    )
    by_type = (
        queryset.values("incident_type__name")
        .annotate(count=Count("pk"))
        .order_by("-count", "incident_type__name")[:6]
    )
    return {
        **counts,
        "students": queryset.values("student").distinct().count(),
        "by_type": [{"name": r["incident_type__name"], "count": r["count"]} for r in by_type],
    }

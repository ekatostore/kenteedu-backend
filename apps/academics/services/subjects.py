"""Subjects and teaching assignments (screen 06/03 and the class–subject–teacher table)."""

from django.db.models import Count, Prefetch, Q

from apps.audit.services import record_event
from apps.core.errors import ApiError, Conflict
from apps.tenancy.context import atomic

from .. import templates
from ..models import ClassSubject, Department, GradeLevel, SchoolClass, Subject

FIELDS = ("code", "name", "department", "kind", "periods_per_week")


def catalogue():
    return (
        Subject.objects.select_related("department")
        .prefetch_related(Prefetch("levels", queryset=GradeLevel.objects.order_by("position")))
        .annotate(
            classes=Count("assignments", distinct=True),
            unassigned=Count(
                "assignments", filter=Q(assignments__teacher__isnull=True), distinct=True
            ),
        )
        .order_by("name")
    )


def _check_code(code: str, *, exclude=None) -> str:
    code = code.strip().upper()
    if not code:
        raise ApiError(
            "Give the subject a short code.",
            code="invalid",
            extra={"code": ["Give the subject a short code, like MTH."]},
        )
    clash = Subject.objects.filter(code=code)
    if exclude is not None:
        clash = clash.exclude(pk=exclude.pk)
    if clash.exists():
        raise Conflict(
            f"{code} is already used by another subject.",
            code="code_taken",
            extra={"code": ["Another subject has this code."]},
        )
    return code


def create(data: dict, *, by=None, request=None) -> Subject:
    with atomic():
        values = {f: data[f] for f in FIELDS if f in data}
        values["code"] = _check_code(data.get("code", ""))
        subject = Subject.objects.create(**values)
        if "levels" in data:
            subject.levels.set(data["levels"])
            _sync_classes(subject)
        record_event(
            "academics.subject_created",
            actor=by,
            target=subject,
            summary=f"{subject.code} · {subject.name}",
            request=request,
        )
    return subject


def update(subject: Subject, data: dict, *, by=None, request=None) -> Subject:
    with atomic():
        if "code" in data:
            data = {**data, "code": _check_code(data["code"], exclude=subject)}
        for field in FIELDS:
            if field in data:
                setattr(subject, field, data[field])
        subject.save()
        if "levels" in data:
            subject.levels.set(data["levels"])
            _sync_classes(subject)
        record_event(
            "academics.subject_updated",
            actor=by,
            target=subject,
            summary=f"{subject.code} · {subject.name}",
            request=request,
        )
    return subject


def delete(subject: Subject, *, by=None, request=None) -> None:
    with atomic():
        ClassSubject.objects.filter(subject=subject).delete()
        subject.delete(by=by)
        record_event(
            "academics.subject_deleted",
            actor=by,
            target=subject,
            summary=f"{subject.code} · {subject.name}",
            request=request,
        )


def _sync_classes(subject: Subject) -> None:
    """Every class of the subject's levels gets a row (teacher still to choose); classes of
    levels no longer offered lose theirs."""
    classes = SchoolClass.objects.filter(level__in=subject.levels.all())
    ClassSubject.objects.filter(subject=subject).exclude(school_class__in=classes).delete()
    have = set(
        ClassSubject.objects.filter(subject=subject).values_list("school_class_id", flat=True)
    )
    ClassSubject.objects.bulk_create(
        [
            ClassSubject(school_class=c, subject=subject, periods_per_week=subject.periods_per_week)
            for c in classes
            if c.pk not in have
        ]
    )


def sync_new_class(school_class: SchoolClass) -> None:
    """A class added later gets its level's subjects."""
    for subject in Subject.objects.filter(levels=school_class.level_id):
        ClassSubject.objects.get_or_create(
            school_class=school_class,
            subject=subject,
            defaults={"periods_per_week": subject.periods_per_week},
        )


def copy_teachers(source: SchoolClass, target: SchoolClass) -> None:
    for row in ClassSubject.objects.filter(school_class=source):
        ClassSubject.objects.update_or_create(
            school_class=target,
            subject=row.subject,
            defaults={"teacher": row.teacher, "periods_per_week": row.periods_per_week},
        )


def apply_template(key: str, *, by=None, request=None) -> int:
    """Adds the template's subjects that aren't there yet (by code). Never deletes."""
    template = templates.SUBJECT_TEMPLATES.get(key)
    if template is None:
        raise ApiError("That subject list doesn’t exist.", code="invalid_template")
    levels = list(GradeLevel.objects.order_by("position"))
    by_name = {level.name: level for level in levels}
    added = 0
    with atomic():
        for item in template["subjects"]:
            if Subject.objects.filter(code=item.code).exists():
                continue
            chosen = templates.subject_levels(item, [level.name for level in levels])
            if not chosen:
                continue
            department = None
            if item.department:
                department = Department.objects.filter(name__iexact=item.department).first()
            subject = Subject.objects.create(
                code=item.code,
                name=item.name,
                department=department,
                kind=item.kind,
                periods_per_week=item.periods,
            )
            subject.levels.set([by_name[name] for name in chosen])
            _sync_classes(subject)
            added += 1
        record_event(
            "academics.subjects_template",
            actor=by,
            summary=f"{template['label']} · {added} subject{'s' if added != 1 else ''}",
            request=request,
        )
    return added


# --- assignments ----------------------------------------------------------------------------


def assignments(*, school_class=None, teacher=None):
    queryset = ClassSubject.objects.select_related(
        "school_class__level", "subject", "teacher"
    ).filter(subject__deleted_at__isnull=True, school_class__deleted_at__isnull=True)
    if school_class is not None:
        queryset = queryset.filter(school_class=school_class)
    if teacher is not None:
        queryset = queryset.filter(teacher=teacher)
    return queryset.order_by(
        "school_class__level__position", "school_class__section", "subject__name"
    )


def save_assignments(rows: list[dict], *, by=None, request=None) -> int:
    """rows: [{assignment, teacher (Staff|None), periods_per_week?}]"""
    with atomic():
        for row in rows:
            assignment = row["assignment"]
            if row.get("teacher") is not None and row["teacher"].staff_type != "teaching":
                raise ApiError(
                    f"{row['teacher'].full_name} isn’t teaching staff.", code="not_teaching_staff"
                )
            assignment.teacher = row.get("teacher")
            if row.get("periods_per_week") is not None:
                assignment.periods_per_week = row["periods_per_week"]
            assignment.save()
        record_event(
            "academics.assignments_saved",
            actor=by,
            summary=f"{len(rows)} assignment{'s' if len(rows) != 1 else ''}",
            request=request,
        )
    return len(rows)


def attention(queryset=None) -> list[dict]:
    """ "Needs attention" on the assignment table: no teacher, or a teacher who's away."""
    queryset = queryset if queryset is not None else assignments()
    items = []
    for row in queryset:
        if row.teacher is None:
            items.append(
                {
                    "assignment": row.pk,
                    "kind": "no_teacher",
                    "message": f"{row.subject.name} in {row.school_class.name} has no teacher",
                }
            )
        elif row.teacher.status != "active":
            items.append(
                {
                    "assignment": row.pk,
                    "kind": "teacher_away",
                    "message": f"{row.teacher.full_name} ({row.subject.name}, "
                    f"{row.school_class.name}) is {row.teacher.get_status_display().lower()}",
                }
            )
    return items


def teaching_load(staff) -> dict:
    rows = assignments(teacher=staff)
    return {
        "classes": rows.values("school_class").distinct().count(),
        "subjects": rows.values("subject").distinct().count(),
        "periods": sum(r.periods_per_week for r in rows),
    }

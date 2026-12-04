"""Exams & assessments (screen 06/06): the term's assessments with their progress, and the
New assessment form."""

from collections import Counter

from django.db.models import Count, Q
from django.utils import timezone

from apps.academics.models import ClassSubject, SchoolClass, Term
from apps.academics.services.terms import ensure_open
from apps.audit.services import record_event
from apps.core.errors import ApiError, Conflict
from apps.people.models import Enrollment
from apps.tenancy.context import atomic

from .. import rules
from ..models import Assessment, GradeSheet

STATUSES = {
    "draft": "Draft",
    "scheduled": "Scheduled",
    "grading": "Grading",
    "published": "Published",
}
FIELDS = (
    "name",
    "kind",
    "component",
    "max_score",
    "weight",
    "subject",
    "starts_on",
    "ends_on",
    "status",
)


def _classes(data: dict) -> list[SchoolClass]:
    chosen = {c.pk: c for c in data.get("classes", [])}
    for level in data.get("levels", []):
        for school_class in level.classes.all():
            chosen.setdefault(school_class.pk, school_class)
    return list(chosen.values())


def _check(term: Term, data: dict, classes: list[SchoolClass]) -> None:
    if not classes:
        raise ApiError(
            "Choose at least one class.",
            code="invalid",
            extra={"classes": ["Choose at least one class."]},
        )
    starts, ends = data.get("starts_on"), data.get("ends_on")
    if starts and ends and ends < starts:
        raise ApiError(
            "The last day can’t be before the first.",
            code="invalid",
            extra={"ends_on": ["The last day can’t be before the first."]},
        )
    for day in (starts, ends):
        if day and not term.starts_on <= day <= term.ends_on:
            raise ApiError(
                f"{day:%d %b %Y} isn’t in {term.name}.",
                code="invalid",
                extra={"starts_on": [f"Choose a date in {term.name}."]},
            )
    if data.get("component") == rules.NONE and data.get("weight"):
        raise ApiError("An assessment that doesn’t count can’t have a weight.", code="invalid")


# --- what a teacher may set -----------------------------------------------------------------------

# Subject teachers set their own class work (class tests, assignments, projects, homework,
# quizzes) for the subjects and classes they teach. End-of-term exams, and anything counting
# toward the exam part of the total, are set by the exams office or an admin.
TEACHER_KINDS = tuple(k for k in rules.KINDS if k != "exam")
TEACHER_COMPONENTS = (rules.CLASS, rules.NONE)
SHAPE = {"component", "max_score", "weight", "subject", "classes", "levels", "status"}


def teaching(account) -> dict:
    """subject pk → the pks of the classes this person teaches it to (as subject teacher)."""
    found: dict[int, set[int]] = {}
    for subject_id, class_id in ClassSubject.objects.filter(
        teacher__account=account, school_class__deleted_at__isnull=True
    ).values_list("subject_id", "school_class_id"):
        found.setdefault(subject_id, set()).add(class_id)
    return found


def check_teacher(account, term: Term, data: dict, *, assessment: Assessment | None = None) -> None:
    """The rules for staff who aren't whole-school (403/400/409 with a reason)."""
    current = {
        "kind": assessment.kind if assessment else "exam",
        "component": assessment.component if assessment else rules.EXAM,
        "subject": assessment.subject if assessment else None,
    }
    kind = data.get("kind", current["kind"])
    component = data.get("component", current["component"])
    subject = data["subject"] if "subject" in data else current["subject"]
    if kind == "exam" or component == rules.EXAM:
        raise ApiError(
            "End-of-term exams are set by the exams office or an admin. Set a class test, "
            "assignment, project, homework or quiz, counting toward the class score or not "
            "at all.",
            code="class_work_only",
            status=403,
        )
    if data.get("levels"):
        raise ApiError(
            "Choose the classes you teach one by one.", code="permission_denied", status=403
        )
    if subject is None:
        raise ApiError(
            "Choose the subject this is for.",
            code="invalid",
            extra={"subject": ["Choose the subject this is for."]},
        )
    classes = (
        list(data.get("classes", []))
        if "classes" in data
        else list(assessment.classes.all())
        if assessment
        else []
    )
    taught = teaching(account).get(subject.pk, set())
    others = [c.name for c in classes if c.pk not in taught]
    if others:
        raise ApiError(
            f"You don’t teach {subject.name} in {', '.join(others)}.",
            code="permission_denied",
            status=403,
        )
    if assessment is not None and not set(data) & SHAPE:
        return  # a new name or date doesn't change anyone's results
    locked = list(
        GradeSheet.objects.filter(
            term=term,
            subject=subject,
            school_class__in=classes,
            status__in=[GradeSheet.Status.SUBMITTED, GradeSheet.Status.APPROVED],
        ).select_related("school_class")
    )
    if locked:
        names = ", ".join(sheet.school_class.name for sheet in locked)
        raise Conflict(
            f"{subject.name} for {names} is already submitted for approval. Ask the head "
            "teacher to send it back first, then add or change the assessment.",
            code="results_submitted",
        )


def create(term: Term, data: dict, *, by=None, request=None) -> Assessment:
    ensure_open(term)
    classes = _classes(data)
    _check(term, data, classes)
    with atomic():
        assessment = Assessment.objects.create(
            term=term, created_by=by, **{f: data[f] for f in FIELDS if f in data}
        )
        assessment.classes.set(classes)
        record_event(
            "exams.assessment_created",
            actor=by,
            target=assessment,
            summary=f"{assessment.name} · {len(classes)} classes",
            request=request,
        )
    return assessment


def _approved(assessment: Assessment) -> bool:
    return (
        GradeSheet.objects.filter(
            term=assessment.term,
            school_class__in=assessment.classes.all(),
            status=GradeSheet.Status.APPROVED,
        )
        .filter(Q(subject=assessment.subject) if assessment.subject_id else Q())
        .exists()
    )


def update(assessment: Assessment, data: dict, *, by=None, request=None) -> Assessment:
    ensure_open(assessment.term)
    if _approved(assessment) and set(data) & {
        "component",
        "max_score",
        "weight",
        "subject",
        "classes",
        "levels",
    }:
        raise Conflict(
            "Some results using this assessment are approved. Ask the head "
            "teacher to send them back before changing how it counts.",
            code="results_approved",
        )
    classes = (
        _classes(data)
        if ("classes" in data or "levels" in data)
        else list(assessment.classes.all())
    )
    merged = {
        f: data.get(f, getattr(assessment, f))
        for f in ("starts_on", "ends_on", "component", "weight")
    }
    _check(assessment.term, merged, classes)
    with atomic():
        for field in FIELDS:
            if field in data:
                setattr(assessment, field, data[field])
        assessment.save()
        if "classes" in data or "levels" in data:
            assessment.classes.set(classes)
        record_event(
            "exams.assessment_updated",
            actor=by,
            target=assessment,
            summary=assessment.name,
            request=request,
        )
    return assessment


def delete(assessment: Assessment, *, by=None, request=None) -> None:
    ensure_open(assessment.term)
    count = assessment.scores.count()
    if count:
        raise Conflict(
            f"{count} score{'s have' if count != 1 else ' has'} been entered for "
            f"{assessment.name}. Clear them first, or set it to Draft to hide it.",
            code="has_scores",
            extra={"scores": count},
        )
    with atomic():
        assessment.delete(by=by)
        record_event(
            "exams.assessment_deleted",
            actor=by,
            target=assessment,
            summary=assessment.name,
            request=request,
        )


def listing(term: Term, *, status: str = "", q: str = "", classes=None) -> list[dict]:
    """The table: classes, date, weight (its share), progress and status."""
    queryset = (
        Assessment.objects.filter(term=term)
        .select_related("subject")
        .prefetch_related("classes__level")
        .annotate(
            scored=Count("scores", filter=Q(scores__value__isnull=False) | ~Q(scores__mark=""))
        )
    )
    if classes is not None:  # by id, so the score count isn't multiplied by the join
        queryset = queryset.filter(
            pk__in=Assessment.objects.filter(classes__in=classes).values("pk")
        )
    if q:
        queryset = queryset.filter(name__icontains=q.strip())
    sizes = Counter(
        dict(
            Enrollment.objects.filter(
                year=term.year, left_on__isnull=True, student__status="active"
            )
            .values_list("school_class")
            .annotate(n=Count("id"))
        )
    )
    subjects_per_class = Counter(
        dict(
            ClassSubject.objects.filter(subject__deleted_at__isnull=True)
            .values_list("school_class")
            .annotate(n=Count("id"))
        )
    )
    taught = set(ClassSubject.objects.values_list("school_class_id", "subject_id"))
    today = timezone.localdate()
    approved = set(
        GradeSheet.objects.filter(term=term, status=GradeSheet.Status.APPROVED).values_list(
            "school_class_id", "subject_id"
        )
    )
    rows = []
    for assessment in queryset:
        own = list(assessment.classes.all())
        if assessment.subject_id:
            pairs = [
                (c.pk, assessment.subject_id)
                for c in own
                if (c.pk, assessment.subject_id) in taught
            ]
            expected = sum(sizes[c] for c, _ in pairs)
        else:
            pairs = [(c, s) for c, s in taught if c in {x.pk for x in own}]
            expected = sum(sizes[c.pk] * subjects_per_class[c.pk] for c in own)
        if assessment.status == Assessment.Status.DRAFT:
            key = "draft"
        elif assessment.starts_on and assessment.starts_on > today:
            key = "scheduled"
        elif pairs and all(p in approved for p in pairs):
            key = "published"
        else:
            key = "grading"
        if status and key != status:
            continue
        rows.append(
            {
                "assessment": assessment,
                "classes": own,
                "classes_label": _label(own),
                "progress": {"scored": min(assessment.scored, expected), "expected": expected},
                "status": key,
                "status_label": STATUSES[key],
            }
        )
    return rows


def _label(classes: list[SchoolClass]) -> str:
    """ "All JHS", "JHS 2A, 2B", "All classes"."""
    if not classes:
        return ""
    every = SchoolClass.objects.count()
    if len(classes) == every:
        return "All classes"
    groups: dict[str, list[SchoolClass]] = {}
    for school_class in classes:
        groups.setdefault(school_class.level.group, []).append(school_class)
    whole = [
        g
        for g, items in groups.items()
        if len(items) == SchoolClass.objects.filter(level__group=g).count()
    ]
    if len(whole) == len(groups) and len(groups) <= 2:
        from apps.academics import templates

        return " & ".join(f"All {templates.STAGE_GROUPS.get(g, g)}" for g in whole)
    names = sorted(c.name for c in classes)
    return ", ".join(names[:4]) + (f" +{len(names) - 4}" if len(names) > 4 else "")

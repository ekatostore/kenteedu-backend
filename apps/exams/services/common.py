"""What the exams services share: the grading scale for a class, the class list for a term,
which assessments a gradebook has, and who may enter or approve results."""

from decimal import Decimal

from django.db.models import Q

from apps.academics.models import ClassSubject, GradingScale, SchoolClass, Subject, Term
from apps.core.errors import ApiError
from apps.people.models import Student

from .. import rules
from ..models import Assessment


def scale_for(school_class: SchoolClass) -> GradingScale:
    """The level's scale, else the school's default (Academic setup → Grading)."""
    scale = school_class.level.grading_scale
    if scale is None or scale.deleted_at is not None:
        scale = GradingScale.objects.order_by("-is_default", "name").first()
    if scale is None:
        raise ApiError(
            "Set up a grading scale first (Academic setup → Grading).", code="no_grading_scale"
        )
    return scale


def bands(scale: GradingScale) -> list[rules.Band]:
    return [
        rules.Band(b.grade, b.low, b.high, b.remark, b.interpretation) for b in scale.bands.all()
    ]


def students(term: Term, school_class: SchoolClass) -> list[Student]:
    """The class list for the term: enrolled that year, not left before the term began."""
    return list(
        Student.objects.filter(
            enrollments__year=term.year,
            enrollments__school_class=school_class,
        )
        .filter(Q(enrollments__left_on__isnull=True) | Q(enrollments__left_on__gte=term.starts_on))
        .exclude(status=Student.Status.PENDING)
        .distinct()
        .order_by("last_name", "first_name")
    )


def assessments(term: Term, school_class: SchoolClass, subject: Subject) -> list[Assessment]:
    """The gradebook's columns: open assessments for the class, for this subject or all."""
    return list(
        Assessment.objects.filter(term=term, classes=school_class, status=Assessment.Status.OPEN)
        .filter(Q(subject__isnull=True) | Q(subject=subject))
        .order_by("component", "starts_on", "created_at")
        .distinct()
    )


def counted(items: list[Assessment]) -> list[rules.Counted]:
    return [
        rules.Counted(
            a.pk, a.component, float(a.max_score), float(a.weight) if a.weight is not None else None
        )
        for a in items
    ]


def takes(school_class: SchoolClass, subject: Subject) -> ClassSubject:
    found = (
        ClassSubject.objects.select_related("teacher")
        .filter(school_class=school_class, subject=subject)
        .first()
    )
    if found is None:
        raise ApiError(f"{school_class.name} doesn’t take {subject.name}.", code="not_taught")
    return found


def whole_school(account) -> bool:
    return account.role.data_scope == "all"


def teaches(account, school_class: SchoolClass, subject: Subject) -> bool:
    return ClassSubject.objects.filter(
        school_class=school_class, subject=subject, teacher__account=account
    ).exists()


def leads(account, school_class: SchoolClass) -> bool:
    return school_class.class_teacher_id == account.pk


def can_view_sheet(account, school_class: SchoolClass, subject: Subject) -> bool:
    """A gradebook is seen by its subject teacher, the class's class teacher (every subject
    of their class) and whole-school staff; not by the class's other subject teachers."""
    return (
        whole_school(account)
        or leads(account, school_class)
        or teaches(account, school_class, subject)
    )


def can_enter(account, school_class: SchoolClass, subject: Subject) -> bool:
    """Scores are entered by the subject's teacher (or anyone who sees the whole school)."""
    return whole_school(account) or teaches(account, school_class, subject)


def visible_classes(account):
    """Classes a person may look at results for."""
    from apps.people.services import scope

    queryset = SchoolClass.objects.select_related("level")
    if whole_school(account):
        from apps.campuses.services import limit_classes

        return limit_classes(account, queryset)
    if account.role.data_scope == "own_classes":
        return queryset.filter(pk__in=scope.class_ids_for(account))
    return queryset.none()


def number(value) -> float | None:
    return None if value is None else float(value)


def decimal(value: float | None) -> Decimal | None:
    return None if value is None else Decimal(str(round(float(value), 2)))

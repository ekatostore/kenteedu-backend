"""Students: enrollment (screen 05/03), the list's figures (05/01), changes, and leaving
(05/09). Records are never deleted: leavers keep their history, read-only."""

from datetime import date, timedelta

from django.db.models import Count, Q
from django.utils import timezone

from apps.academics.models import SchoolClass
from apps.academics.services.years import current_year
from apps.audit.services import record_event
from apps.core.errors import ApiError, Conflict
from apps.tenancy.context import atomic

from ..models import Enrollment, Student, StudentHealth
from . import guardians as guardian_service
from .numbers import next_admission_number

PERSONAL = (
    "first_name",
    "middle_name",
    "last_name",
    "date_of_birth",
    "gender",
    "nationality",
    "religion",
    "home_languages",
    "address",
    "digital_address",
    "house",
    "admission_date",
    "previous_school",
)
HEALTH = ("blood_group", "allergies", "conditions", "doctor", "emergency_phone")
LEAVING_REASONS = {
    "transfer": "Transfer to another school",
    "withdrawn": "Withdrawn by parent",
    "relocation": "Relocation",
    "other": "Other",
}
# Set by year-end promotion (05/08), not chosen on the transfer / withdraw form.
LEFT_LABELS = {
    **LEAVING_REASONS,
    "end_of_year": "Left at the end of the year",
    "graduated": "Completed the school (alumni)",
}


def _year():
    year = current_year()
    if year is None:
        raise ApiError(
            "Set the current academic year first (Academic setup).", code="no_current_year"
        )
    return year


def enrolled_count(school_class: SchoolClass, year) -> int:
    return Enrollment.objects.filter(
        school_class=school_class,
        year=year,
        left_on__isnull=True,
        student__status=Student.Status.ACTIVE,
    ).count()


def _check_space(school_class: SchoolClass, year, *, allow_over: bool) -> None:
    if allow_over:
        return
    taken = enrolled_count(school_class, year)
    if taken >= school_class.capacity:
        raise Conflict(
            f"{school_class.name} is full ({taken}/{school_class.capacity}). Choose another "
            "class, or raise its capacity.",
            code="class_full",
            extra={"school_class": [f"{school_class.name} is full."]},
        )


def enroll(data: dict, *, by=None, request=None, draft: bool = False) -> Student:
    """New student enrollment. data has the personal fields, school_class, guardians
    (list) and, with the Health module, health."""
    year = _year()
    school_class = data["school_class"]
    with atomic():
        _check_space(school_class, year, allow_over=data.get("allow_over_capacity", False))
        admission_date = data.get("admission_date") or timezone.localdate()
        number = (data.get("admission_number") or "").strip().upper()
        if number and Student.objects.filter(admission_number=number).exists():
            raise Conflict(
                "That admission number is already used.",
                code="number_taken",
                extra={"admission_number": ["Already used by another student."]},
            )
        student = Student.objects.create(
            admission_number=number or next_admission_number(admission_date.year),
            status=Student.Status.PENDING if draft else Student.Status.ACTIVE,
            created_by=by,
            **{f: data[f] for f in PERSONAL if f in data and f != "admission_date"},
            admission_date=admission_date,
        )
        Enrollment.objects.create(
            student=student, year=year, school_class=school_class, enrolled_on=admission_date
        )
        for link in data.get("guardians", []):
            guardian_service.attach(student, link, by=by, request=request)
        if data.get("health"):
            StudentHealth.objects.create(
                student=student, **{f: data["health"].get(f, "") for f in HEALTH}
            )
        record_event(
            "people.student_enrolled",
            actor=by,
            target=student,
            summary=f"{student.full_name} · {student.admission_number} · {school_class.name}"
            + (" · draft" if draft else ""),
            request=request,
        )
    return student


def update(student: Student, data: dict, *, by=None, request=None) -> Student:
    changed = []
    with atomic():
        for field in PERSONAL:
            if field in data and getattr(student, field) != data[field]:
                setattr(student, field, data[field])
                changed.append(field.replace("_", " "))
        if data.get("status") in {"pending", "active"} and student.status != data["status"]:
            student.status = data["status"]
            changed.append("status")
        student.save()
        moved = "school_class" in data and move(
            student,
            data["school_class"],
            by=by,
            request=request,
            allow_over=data.get("allow_over_capacity", False),
        )
        if moved:
            changed.append("class")
        if "health" in data:
            health, _ = StudentHealth.objects.get_or_create(student=student)
            for field in HEALTH:
                if field in data["health"]:
                    setattr(health, field, data["health"][field])
            health.save()
            changed.append("health")
        if changed:
            record_event(
                "people.student_updated",
                actor=by,
                target=student,
                summary="Changed " + ", ".join(changed)[:180],
                request=request,
            )
    return student


def move(
    student: Student, school_class: SchoolClass, *, by=None, request=None, allow_over: bool = False
) -> bool:
    year = _year()
    enrollment = Enrollment.objects.filter(student=student, year=year).first()
    if enrollment and enrollment.school_class_id == school_class.pk:
        return False
    _check_space(school_class, year, allow_over=allow_over)
    if enrollment:
        enrollment.school_class = school_class
        enrollment.save(update_fields=["school_class", "updated_at"])
    else:
        Enrollment.objects.create(
            student=student, year=year, school_class=school_class, enrolled_on=timezone.localdate()
        )
    return True


def current_enrollment(student: Student):
    year = current_year()
    if year is None:
        return None
    return (
        Enrollment.objects.select_related("school_class__level")
        .filter(student=student, year=year)
        .first()
    )


def current_classes(student_ids) -> dict:
    """student id → their class this year (for lists that show "JHS 1A" beside a name)."""
    year = current_year()
    if year is None:
        return {}
    return {
        e.student_id: e.school_class
        for e in Enrollment.objects.select_related("school_class__level").filter(
            student_id__in=list(student_ids), year=year
        )
    }


def leave(student: Student, data: dict, *, by=None, request=None) -> Student:
    """Transfer or withdraw (screen 05/09). The record is kept, status Transferred or
    Withdrawn; guardians with no other active child lose portal access on the last day."""
    if student.status not in {Student.Status.ACTIVE, Student.Status.PENDING}:
        raise ApiError("This student has already left.", code="already_left")
    reason = data["reason"]
    with atomic():
        student.status = (
            Student.Status.TRANSFERRED if reason == "transfer" else Student.Status.WITHDRAWN
        )
        student.left_on = data["last_day"]
        student.leaving_reason = reason
        student.new_school = data.get("new_school", "")
        student.leaving_note = data.get("note", "")
        student.save()
        Enrollment.objects.filter(student=student, left_on__isnull=True).update(
            left_on=data["last_day"]
        )
        if data["last_day"] <= timezone.localdate():
            guardian_service.end_portal_access_for_leaver(student, by=by)
        record_event(
            "people.student_left",
            actor=by,
            target=student,
            summary=f"{student.full_name}: {LEAVING_REASONS[reason]}"
            + (f" to {student.new_school}" if student.new_school else "")
            + f" · last day {data['last_day']:%d %b %Y}",
            request=request,
        )
    return student


def restore(student: Student, *, by=None, request=None) -> Student:
    if student.status not in {Student.Status.TRANSFERRED, Student.Status.WITHDRAWN}:
        raise ApiError("Only students who left can be restored.", code="not_left")
    with atomic():
        student.status = Student.Status.ACTIVE
        student.left_on = None
        student.save()
        year = current_year()
        if year is not None:
            Enrollment.objects.filter(student=student, year=year).update(left_on=None)
        record_event(
            "people.student_restored",
            actor=by,
            target=student,
            summary=student.full_name,
            request=request,
        )
    return student


def _attendance(students, term) -> float | None:
    from apps.attendance.services import rate_for

    return rate_for(students, term)


def stats(queryset) -> dict:
    """The four figures on the Students list (for what this person can see)."""
    year = current_year()
    today = timezone.localdate()
    term = year.terms.filter(starts_on__lte=today, ends_on__gte=today).first() if year else None
    term_start = term.starts_on if term else today - timedelta(days=90)
    active = queryset.filter(status=Student.Status.ACTIVE)
    if year is not None:
        active = active.filter(enrollments__year=year, enrollments__left_on__isnull=True)
    counts = active.aggregate(
        enrolled=Count("id", distinct=True),
        girls=Count("id", filter=Q(gender="female"), distinct=True),
        boys=Count("id", filter=Q(gender="male"), distinct=True),
        new=Count("id", filter=Q(admission_date__gte=term_start), distinct=True),
    )
    return {
        "enrolled": counts["enrolled"],
        "girls": counts["girls"],
        "boys": counts["boys"],
        "new_this_term": counts["new"],
        "pending": queryset.filter(status=Student.Status.PENDING).count(),
        "left": queryset.filter(
            status__in=[Student.Status.WITHDRAWN, Student.Status.TRANSFERRED]
        ).count(),
        "average_attendance": _attendance(active, term),
        "year": year.short_name if year else None,
        "term": term.name if term else None,
    }


def search(queryset, params):
    year = current_year()
    queryset = queryset.select_related("account").prefetch_related("guardian_links__guardian")
    status = params.get("status") or "active"
    if status == "left":
        queryset = queryset.filter(
            status__in=[Student.Status.WITHDRAWN, Student.Status.TRANSFERRED]
        )
    elif status != "all":
        queryset = queryset.filter(status=status)
    if params.get("gender") in {"male", "female"}:
        queryset = queryset.filter(gender=params["gender"])
    if params.get("class") and year is not None:
        queryset = queryset.filter(
            enrollments__year=year, enrollments__school_class__public_id=params["class"]
        )
    if params.get("level") and year is not None:
        queryset = queryset.filter(
            enrollments__year=year, enrollments__school_class__level__public_id=params["level"]
        )
    text = (params.get("q") or "").strip()
    if text:
        condition = Q(admission_number__iexact=text)
        words = Q()
        for word in text.split()[:4]:
            words &= (
                Q(first_name__icontains=word)
                | Q(middle_name__icontains=word)
                | Q(last_name__icontains=word)
                | Q(admission_number__icontains=word)
            )
        queryset = queryset.filter(condition | words)
    return queryset.distinct().order_by("last_name", "first_name")


def age(born: date | None, today: date | None = None) -> int | None:
    if born is None:
        return None
    today = today or timezone.localdate()
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))

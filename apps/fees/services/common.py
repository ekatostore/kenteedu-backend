"""What the fees services share: numbers, who's billed, families, and staff children."""

from django.db.models import Q
from django.utils import timezone

from apps.academics.models import GradeLevel, Term
from apps.core.models import format_reference, next_number
from apps.people.models import Enrollment, Guardian, Staff, Student, StudentGuardian
from apps.tenancy.context import database_alias

from .. import rules


def invoice_number() -> str:
    year = timezone.localdate().year
    return format_reference("INV", year, next_number("INV", year=year, using=database_alias()))


def receipt_number() -> str:
    year = timezone.localdate().year
    return format_reference("RC", year, next_number("RC", year=year, using=database_alias()))


def billable_students(term: Term, levels) -> list[tuple[Student, Enrollment]]:
    """Active students in the levels' classes that year, with their enrollment."""
    enrollments = Enrollment.objects.select_related("student", "school_class__level").filter(
        year=term.year,
        school_class__level__in=levels,
        left_on__isnull=True,
        student__status=Student.Status.ACTIVE,
    )
    return [
        (e.student, e) for e in enrollments.order_by("student__last_name", "student__first_name")
    ]


def family_heads(term: Term) -> set[int]:
    """Students who pay family items and no sibling discount: the eldest of each family
    among this year's active students."""
    active = Student.objects.filter(
        status=Student.Status.ACTIVE, enrollments__year=term.year
    ).distinct()
    links = list(
        StudentGuardian.objects.filter(student__in=active).values_list("student_id", "guardian_id")
    )
    family = rules.families(links)
    return rules.eldest(list(active.values_list("pk", "date_of_birth")), family)


def staff_children() -> set[int]:
    """Students with a guardian who works at the school (same portal account or phone)."""
    phones = set(
        Staff.objects.exclude(status="former").exclude(phone="").values_list("phone", flat=True)
    )
    accounts = set(
        Staff.objects.exclude(status="former")
        .exclude(account=None)
        .values_list("account_id", flat=True)
    )
    guardians = Guardian.objects.filter(Q(phone__in=phones) | Q(account_id__in=accounts))
    return set(
        StudentGuardian.objects.filter(guardian__in=guardians).values_list("student_id", flat=True)
    )


def stage_label(level: GradeLevel) -> str:
    """'Kindergarten', 'Lower Primary', 'JHS': the design's level groups."""
    return level.stage or level.name


def opt_ins(students) -> dict[int, set[str]]:
    from ..models import FeeOptIn

    found: dict[int, set[str]] = {}
    for student_id, name in FeeOptIn.objects.filter(student__in=students).values_list(
        "student_id", "item_name"
    ):
        found.setdefault(student_id, set()).add(name.lower())
    return found


def bus_riders(term: Term, students) -> dict:
    """student id → their route's fare (None: the fee structure's bus amount) for students
    riding the school bus at any time in the term (the Transport module)."""
    from apps.transport.services import riders_in_term

    return riders_in_term(term, students)


def boarders(term: Term, students) -> dict:
    """student id → their hostel's fee (None: the fee structure's boarding amount) for
    students boarding at any time in the term (the Hostel module)."""
    from apps.hostel.services import boarders_in_term

    return boarders_in_term(term, students)

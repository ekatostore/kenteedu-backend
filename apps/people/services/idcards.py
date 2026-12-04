"""Student ID cards (screen 05/12): the class's cards as a PDF, and checking a card's QR code
(for gate check-in)."""

from django.conf import settings

from apps.academics.models import AcademicYear, SchoolClass
from apps.audit.services import record_event
from apps.core.ghana import format_ghana_phone

from .. import idcard_rules as rules
from .. import idcards_pdf
from ..models import Enrollment, Student
from . import photos


def _secret() -> str:
    return f"{settings.SECRET_KEY}:student-id-cards"


def school_info(year: AcademicYear) -> dict:
    from apps.school.models import SchoolLogo, SchoolProfile

    profile = SchoolProfile.objects.filter(pk=1).first()
    logo = SchoolLogo.objects.filter(pk=1).first()
    return {
        "name": profile.name if profile else "",
        "year": year.short_name,
        "primary_colour": (profile.primary_colour if profile else "") or "#123B2A",
        "address": ", ".join(
            p for p in ((profile.street_address, profile.city) if profile else ()) if p
        ),
        "phone": format_ghana_phone(profile.phone) if profile and profile.phone else "",
        "logo": bytes(logo.content) if logo and logo.content_type == "image/png" else None,
    }


def students_in(school_class: SchoolClass, year: AcademicYear, *, visible=None) -> list[Student]:
    found = Student.objects.filter(
        status=Student.Status.ACTIVE,
        enrollments__year=year,
        enrollments__school_class=school_class,
        enrollments__left_on__isnull=True,
    )
    if visible is not None:
        found = found.filter(pk__in=visible.values("pk"))
    return list(found.distinct().order_by("last_name", "first_name"))


def cards(
    students: list[Student], school_class: SchoolClass, year: AcademicYear, *, school_slug: str
) -> list[dict]:
    from apps.attendance.services import primary_guardians

    guardians = primary_guardians([s.pk for s in students])
    made = []
    for student in students:
        link = guardians.get(student.pk)
        phone = link.guardian.phone if link and link.guardian.phone else ""
        made.append(
            {
                "name": student.full_name,
                "short_name": f"{student.first_name.split()[0]} {student.last_name}",
                "initials": rules.initials(student.first_name, student.last_name),
                "photo": photos.content(student),
                "admission_number": student.admission_number,
                "class_name": school_class.name,
                "guardian_phone": format_ghana_phone(phone) if phone else "",
                "valid_to": rules.valid_to(year.ends_on),
                "token": rules.card_token(
                    _secret(),
                    school=school_slug,
                    admission_number=student.admission_number,
                    year=year.short_name,
                ),
            }
        )
    return made


def render(
    school_class: SchoolClass,
    year: AcademicYear,
    *,
    school_slug: str,
    layout: str,
    side: str,
    use_qr: bool,
    visible=None,
    by=None,
    request=None,
) -> tuple[bytes, int]:
    students = students_in(school_class, year, visible=visible)
    content = idcards_pdf.render(
        cards(students, school_class, year, school_slug=school_slug),
        school_info(year),
        layout=layout,
        side=side,
        use_qr=use_qr,
    )
    record_event(
        "people.id_cards_printed",
        actor=by,
        target=school_class,
        request=request,
        summary=f"{school_class.name} · {len(students)} cards",
    )
    return content, len(students)


def check(token: str, *, school_slug: str) -> dict | None:
    """A scanned QR code: the student if the card is genuine, this school's, and current."""
    found = rules.read_token(_secret(), token)
    if found is None or found["school"] != school_slug:
        return None
    student = Student.objects.filter(admission_number=found["admission_number"]).first()
    if student is None:
        return None
    enrollment = (
        Enrollment.objects.select_related("school_class", "year")
        .filter(student=student, left_on__isnull=True)
        .order_by("-year__starts_on")
        .first()
    )
    current = bool(enrollment and enrollment.year.short_name == found["year"])
    return {
        "student": student,
        "class_name": enrollment.school_class.name if enrollment else "",
        "card_year": found["year"],
        "active": student.status == Student.Status.ACTIVE and current,
    }

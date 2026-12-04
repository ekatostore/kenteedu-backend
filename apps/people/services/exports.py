"""CSV exports of the student, staff and guardian lists (the Export buttons).

School exports are built in memory, not streamed: a streamed body would be read after the
request has left the school's database. 5,000 rows is well under a megabyte."""

from django.http import HttpResponse
from django.utils import timezone

from apps.audit.services import record_event
from apps.core.csvexport import csv_rows
from apps.core.ghana import format_ghana_phone

from ..models import Enrollment

PORTAL_LABELS = {"active": "Active", "invited": "Invited", "none": "Not invited"}


def _response(name: str, header: list[str], rows) -> HttpResponse:
    response = HttpResponse("".join(csv_rows(header, rows)), content_type="text/csv; charset=utf-8")
    stamp = timezone.localdate().isoformat()
    response["Content-Disposition"] = f'attachment; filename="{name}-{stamp}.csv"'
    return response


def students(queryset, *, year, by=None, request=None) -> HttpResponse:
    classes = (
        dict(
            Enrollment.objects.filter(year=year, student__in=queryset).values_list(
                "student_id", "school_class__level__name"
            )
        )
        if year
        else {}
    )
    sections = (
        dict(
            Enrollment.objects.filter(year=year, student__in=queryset).values_list(
                "student_id", "school_class__section"
            )
        )
        if year
        else {}
    )
    queryset = queryset.prefetch_related("guardian_links__guardian")
    header = [
        "Admission number",
        "First name",
        "Middle name",
        "Last name",
        "Gender",
        "Date of birth",
        "Class",
        "Status",
        "Admission date",
        "House",
        "Primary guardian",
        "Guardian phone",
    ]

    def class_name(pk):
        level, section = classes.get(pk), sections.get(pk, "")
        if not level:
            return ""
        return f"{level}{'' if len(section) <= 2 else ' '}{section}"

    def rows():
        for student in queryset:
            links = sorted(student.guardian_links.all(), key=lambda link: not link.is_primary)
            guardian = links[0].guardian if links else None
            yield [
                student.admission_number,
                student.first_name,
                student.middle_name,
                student.last_name,
                student.get_gender_display(),
                student.date_of_birth.isoformat() if student.date_of_birth else "",
                class_name(student.pk),
                student.get_status_display(),
                student.admission_date.isoformat() if student.admission_date else "",
                student.house,
                guardian.full_name if guardian else "",
                format_ghana_phone(guardian.phone) if guardian else "",
            ]

    record_event(
        "students.exported", actor=by, summary=f"{queryset.count()} students", request=request
    )
    return _response("students", header, rows())


def staff(queryset, *, by=None, request=None) -> HttpResponse:
    header = [
        "Staff ID",
        "Title",
        "First name",
        "Last name",
        "Type",
        "Department",
        "Position",
        "Phone",
        "Email",
        "Role",
        "Account",
        "Status",
        "Date joined",
    ]
    rows = (
        [
            person.staff_id,
            person.title,
            person.first_name,
            person.last_name,
            person.get_staff_type_display(),
            person.department.name if person.department else "",
            person.position,
            format_ghana_phone(person.phone) if person.phone else "",
            person.email,
            person.account.role.name if person.account else "",
            person.account.get_status_display() if person.account else "No account",
            person.get_status_display(),
            person.date_joined.isoformat() if person.date_joined else "",
        ]
        for person in queryset
    )
    record_event("staff.exported", actor=by, summary=f"{queryset.count()} staff", request=request)
    return _response("staff", header, rows)


def guardians(queryset, *, by=None, request=None) -> HttpResponse:
    queryset = queryset.prefetch_related("child_links__student")
    header = ["Name", "Phone", "Email", "Occupation", "Children", "Parent portal"]
    rows = (
        [
            guardian.full_name,
            format_ghana_phone(guardian.phone),
            guardian.email,
            guardian.occupation,
            "; ".join(
                f"{link.student.short_name} ({link.relationship})"
                for link in guardian.child_links.all()
            ),
            PORTAL_LABELS[guardian.portal_status],
        ]
        for guardian in queryset
    )
    record_event(
        "guardians.exported", actor=by, summary=f"{queryset.count()} guardians", request=request
    )
    return _response("guardians", header, rows)

"""Closing a term and starting the next (screen 06/12: Checks → Carry over → Confirm).

Closing locks the term's attendance and results (services/terms.ensure_open). Closing a
year's last term starts the new year: it becomes current and the old year read-only. Then
promotion (people, screen 05/08) moves students into the new year's classes.
"""

from datetime import date

from django.db.models import Count
from django.utils import timezone

from apps.audit.services import record_event
from apps.core.errors import ApiError, Conflict
from apps.tenancy.context import atomic

from ..models import AcademicYear, ClassSubject, SchoolClass, Term
from . import years


def next_term(term: Term) -> Term | None:
    return Term.objects.filter(year=term.year, number__gt=term.number).order_by("number").first()


def _classes_with_students(term: Term) -> list[SchoolClass]:
    return list(
        SchoolClass.objects.filter(enrollments__year=term.year, enrollments__left_on__isnull=True)
        .distinct()
        .select_related("level")
        .order_by("level__position", "section")
    )


def _check(key, label, detail, done: bool, action=None) -> dict:
    return {
        "key": key,
        "label": label,
        "detail": detail,
        "state": "done" if done else "warning",
        "action": action if not done else None,
    }


def _registers(term: Term, classes: list[SchoolClass], today: date) -> dict:
    from apps.attendance import rules as attendance_rules
    from apps.attendance.models import AttendanceSettings, Register
    from apps.attendance.services import school_days, term_dates

    days = attendance_rules.school_days_in(
        term_dates(term), school_days(), until=min(term.ends_on, today)
    )
    expected = len(classes) * AttendanceSettings.load().registers_per_day
    per_day = dict(
        Register.objects.filter(term=term, status=Register.Status.SUBMITTED)
        .values("date")
        .annotate(n=Count("id"))
        .values_list("date", "n")
    )
    complete = sum(1 for d in days if per_day.get(d, 0) >= expected)
    return _check(
        "registers",
        "All registers submitted",
        f"{complete} of {len(days)} school day{'s' if len(days) != 1 else ''}",
        complete == len(days),
        {"label": "Open attendance", "link": "/attendance/reports"},
    )


def _grades(term: Term, classes: list[SchoolClass]) -> dict:
    from apps.exams.models import GradeSheet
    from apps.exams.services.approval import class_is_approved

    approved = sum(1 for c in classes if class_is_approved(term, c)[0])
    waiting = (
        GradeSheet.objects.filter(term=term, status=GradeSheet.Status.SUBMITTED)
        .values("school_class")
        .distinct()
        .count()
    )
    detail = f"{approved} of {len(classes)} classes"
    if waiting:
        detail += f" · {waiting} waiting for approval"
    return _check(
        "grades",
        "Grades submitted",
        detail,
        approved == len(classes),
        {"label": "Review", "link": "/exams/approval"},
    )


def _report_cards(term: Term, classes: list[SchoolClass]) -> dict:
    from apps.exams.models import ReportCard
    from apps.exams.services.common import students

    published = dict(
        ReportCard.objects.filter(term=term, status=ReportCard.Status.PUBLISHED)
        .values("school_class")
        .annotate(n=Count("id"))
        .values_list("school_class", "n")
    )
    done = sum(1 for c in classes if published.get(c.pk, 0) >= len(students(term, c)))
    return _check(
        "report_cards",
        "Report cards published",
        f"{done} of {len(classes)} classes",
        done == len(classes),
        {"label": "Open", "link": "/exams/report-cards"},
    )


def _fees(following: Term | None) -> dict | None:
    from apps.fees.models import Invoice

    if following is None:
        return None
    count = Invoice.objects.filter(term=following, state=Invoice.State.ISSUED).count()
    return _check(
        "fees",
        f"Fees invoices for {following.name}",
        f"{count} invoices" if count else "Not yet generated",
        count > 0,
        {"label": "Generate", "link": "/fees/invoices/generate"},
    )


def checks(term: Term, *, school, today: date | None = None) -> list[dict]:
    """ "Before you close": warnings don't block closing ("Close term anyway")."""
    today = today or timezone.localdate()
    classes = _classes_with_students(term)
    found = [_registers(term, classes, today), _grades(term, classes), _report_cards(term, classes)]
    if "fees" in school.enabled_modules:
        fees = _fees(next_term(term))
        if fees:
            found.append(fees)
    found.append(
        {
            "key": "lock",
            "label": "Attendance & results locked",
            "detail": (
                f"Locked since {term.closed_at:%d %b %Y}"
                if term.closed_at
                else "Will lock when you close the term"
            ),
            "state": "done",
            "action": None,
        }
    )
    return found


def _check_dates(year: AcademicYear, term: Term, starts_on: date, ends_on: date) -> None:
    rows = []
    for t in year.terms.order_by("number"):
        values = {
            "name": t.name,
            "starts_on": t.starts_on,
            "ends_on": t.ends_on,
            "break_starts_on": t.break_starts_on,
            "break_ends_on": t.break_ends_on,
        }
        if t.pk == term.pk:
            values.update(starts_on=starts_on, ends_on=ends_on)
            if t.break_starts_on and not (starts_on <= t.break_starts_on <= ends_on):
                values.update(break_starts_on=None, break_ends_on=None)
        rows.append(values)
    years._check(year.name, year.starts_on, year.ends_on, rows)


def _new_year(data: dict, *, by, request) -> AcademicYear:
    if data.get("id"):
        year = AcademicYear.objects.filter(public_id=data["id"]).first()
        if year is None or year.status != AcademicYear.Status.DRAFT:
            raise ApiError("Choose a new (draft) academic year.", code="invalid_year")
        return year
    return years.save_year({**data, "make_current": False}, by=by, request=request)


def _copy_timetables(source: Term, target: Term, *, by) -> int:
    from apps.timetable.models import Lesson, Timetable
    from apps.timetable.services import LIVE

    taken = set(
        Timetable.objects.filter(term=target, status__in=LIVE).values_list(
            "school_class_id", flat=True
        )
    )
    copied = 0
    for timetable in Timetable.objects.filter(
        term=source, status=Timetable.Status.PUBLISHED
    ).prefetch_related("lessons"):
        if timetable.school_class_id in taken:
            continue
        latest = (
            Timetable.all_objects.filter(school_class_id=timetable.school_class_id, term=target)
            .order_by("-version")
            .first()
        )
        made = Timetable.objects.create(
            school_class_id=timetable.school_class_id,
            term=target,
            version=(latest.version + 1) if latest else 1,
            status=Timetable.Status.PUBLISHED,
            published_at=timezone.now(),
            published_by=by,
        )
        Lesson.objects.bulk_create(
            [
                Lesson(
                    timetable=made,
                    day=x.day,
                    period_id=x.period_id,
                    assignment_id=x.assignment_id,
                    room=x.room,
                )
                for x in timetable.lessons.all()
            ]
        )
        copied += 1
    return copied


def close(term: Term, data: dict, *, school, by=None, request=None) -> dict:
    if term.is_closed:
        raise Conflict(f"{term.name} is already closed.", code="already_closed")
    if term.year.status != AcademicYear.Status.CURRENT:
        raise Conflict("Only terms of the current year can be closed.", code="year_not_current")
    earlier = Term.objects.filter(year=term.year, number__lt=term.number, closed_at__isnull=True)
    if earlier.exists():
        raise Conflict(f"Close {earlier.first().name} first.", code="earlier_term_open")
    found = checks(term, school=school)
    warnings = [c for c in found if c["state"] == "warning"]
    if warnings and not data.get("force"):
        raise Conflict(
            f"{len(warnings)} check{'s' if len(warnings) != 1 else ''} still need attention. "
            "Fix them first, or close the term anyway.",
            code="checks_failing",
            extra={"checks": found},
        )
    following = next_term(term)
    if following is None and not data.get("next_year"):
        raise ApiError(
            f"{term.name} is the last term of {term.year.name}: give the new academic year.",
            code="next_year_required",
        )
    with atomic():
        new_year = None
        if following is not None:
            starts_on = data.get("starts_on") or following.starts_on
            ends_on = data.get("ends_on") or following.ends_on
            if (starts_on, ends_on) != (following.starts_on, following.ends_on):
                _check_dates(term.year, following, starts_on, ends_on)
                following.starts_on, following.ends_on = starts_on, ends_on
                following.save(update_fields=["starts_on", "ends_on", "updated_at"])
        else:
            new_year = _new_year(data["next_year"], by=by, request=request)
            if new_year.starts_on <= term.year.starts_on:
                raise ApiError("The new year must start after this one.", code="invalid_year")
            following = new_year.terms.order_by("number").first()
        term.closed_at = timezone.now()
        term.closed_by = by
        term.save(update_fields=["closed_at", "closed_by", "updated_at"])
        copied = (
            _copy_timetables(term, following, by=by)
            if data.get("keep_timetable", True) and following
            else 0
        )
        cleared = 0
        if not data.get("keep_teachers", True):
            cleared = ClassSubject.objects.exclude(teacher=None).update(teacher=None)
            cleared += SchoolClass.objects.exclude(class_teacher=None).update(class_teacher=None)
        if new_year is not None:
            years.make_current(new_year)  # the old year becomes read-only
        record_event(
            "academics.term_closed",
            actor=by,
            target=term,
            summary=f"{term.year.short_name} {term.name} closed"
            + (f" with {len(warnings)} warning(s)" if warnings else "")
            + (f" · {new_year.name} is now current" if new_year else "")
            + (f" · {copied} timetables carried over" if copied else ""),
            request=request,
        )
    return {
        "term": term,
        "next_term": following,
        "new_year": new_year,
        "timetables_copied": copied,
        "teacher_assignments_cleared": cleared,
        "closed_with_warnings": [c["key"] for c in warnings],
    }


def reopen(term: Term, *, by=None, request=None) -> Term:
    if not term.is_closed:
        raise Conflict(f"{term.name} isn’t closed.", code="not_closed")
    if term.year.status != AcademicYear.Status.CURRENT:
        raise Conflict("Terms of a past year stay closed.", code="year_closed")
    later = Term.objects.filter(year=term.year, number__gt=term.number, closed_at__isnull=False)
    if later.exists():
        raise Conflict(
            f"Reopen {later.order_by('-number').first().name} first.", code="later_term_closed"
        )
    with atomic():
        term.closed_at = None
        term.closed_by = None
        term.save(update_fields=["closed_at", "closed_by", "updated_at"])
        record_event(
            "academics.term_reopened",
            actor=by,
            target=term,
            summary=f"{term.year.short_name} {term.name} reopened",
            request=request,
        )
    return term

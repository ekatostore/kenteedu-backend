"""Registers (screen 06/05), what's due today (teacher dashboard), and the figures used by the
reports (06/13), class detail, the student profile and the Students list."""

from datetime import date, timedelta

from django.db.models import Count, Q
from django.utils import timezone

from apps.academics.models import SchoolClass, Term
from apps.academics.services.terms import ensure_open
from apps.audit.services import record_event
from apps.core.errors import ApiError, Conflict
from apps.core.ghana import format_ghana_phone
from apps.people.models import Enrollment, Student, StudentGuardian
from apps.tenancy.context import atomic, on_commit

from . import rules
from .models import AttendanceSettings, Mark, Register

SUBMITTED = Register.Status.SUBMITTED


# --- who and when -------------------------------------------------------------------------------


UNCHECKED = object()  # save() without offline-sync checks
SYNC_TOLERANCE = timedelta(milliseconds=1)  # JSON dates keep milliseconds only


def classes_for(account):
    """The classes this person may take registers for, and see the attendance of: the
    classes they're class teacher of. Subject teachers don't take registers. Whole-school
    staff see every class and can stand in for an absent class teacher."""
    queryset = SchoolClass.objects.select_related("level", "class_teacher__user")
    data_scope = account.role.data_scope
    if data_scope == "all":
        from apps.campuses.services import limit_classes

        return limit_classes(account, queryset)
    if data_scope == "own_classes":
        return queryset.filter(class_teacher=account)
    return queryset.none()


def term_on(day: date) -> Term | None:
    return Term.objects.select_related("year").filter(starts_on__lte=day, ends_on__gte=day).first()


def term_dates(term: Term | None) -> rules.TermDates | None:
    if term is None:
        return None
    return rules.TermDates(term.starts_on, term.ends_on, term.break_starts_on, term.break_ends_on)


def school_days() -> list[int]:
    from apps.timetable.models import SchoolDay

    return SchoolDay.load().days


def check_date(day: date, session: str, settings_: AttendanceSettings) -> Term:
    term = term_on(day)
    ensure_open(term)
    problem = rules.date_problem(
        day, today=timezone.localdate(), term=term_dates(term), school_days=school_days()
    )
    if problem:
        raise ApiError(problem, code="not_a_school_day", extra={"date": [problem]})
    if session not in settings_.session_keys:
        raise ApiError(
            "This school takes a morning register only. An admin can add an "
            "afternoon register in the attendance settings.",
            code="invalid_session",
        )
    return term


def roster(school_class: SchoolClass, day: date) -> list[Student]:
    """The students in the class that day (joined by then, not left before)."""
    return list(
        Student.objects.filter(
            enrollments__school_class=school_class,
            enrollments__enrolled_on__lte=day,
        )
        .filter(Q(enrollments__left_on__isnull=True) | Q(enrollments__left_on__gte=day))
        .exclude(status=Student.Status.PENDING)
        .distinct()
        .order_by("last_name", "first_name")
    )


# --- one register -------------------------------------------------------------------------------


def find(school_class: SchoolClass, day: date, session: str) -> Register | None:
    return Register.objects.filter(school_class=school_class, date=day, session=session).first()


def sheet(school_class: SchoolClass, day: date, session: str) -> dict:
    """The register screen: every student with their mark (or none yet) and the summary."""
    register = find(school_class, day, session)
    marks = {m.student_id: m for m in register.marks.all()} if register else {}
    students = roster(school_class, day)
    rows = [
        {
            "student": s,
            "status": marks[s.pk].status if s.pk in marks else None,
            "note": marks[s.pk].note if s.pk in marks else "",
        }
        for s in students
    ]
    return {"register": register, "rows": rows, "summary": _summary(rows)}


def _summary(rows) -> dict:
    counts = {status: 0 for status in rules.STATUSES}
    for row in rows:
        if row["status"]:
            counts[row["status"]] += 1
    return {"students": len(rows), **counts, "unmarked": sum(1 for r in rows if not r["status"])}


def same_marks(register: Register, marks: list[dict]) -> bool:
    """Every mark given is already on the register (status and note)."""
    current = {m.student_id: (m.status, m.note) for m in register.marks.all()}
    return all(
        current.get(m["student"].pk) == (m["status"], m.get("note", "")[:200]) for m in marks
    )


def save(
    school,
    school_class: SchoolClass,
    day: date,
    session: str,
    marks: list[dict],
    *,
    submit: bool,
    send_sms: bool,
    account,
    request=None,
    base=UNCHECKED,
    offline: bool = False,
) -> dict:
    """Save draft / Submit register. marks: [{student (Student), status, note}].

    base (offline sync): the register's updated_at the app last saw, or None if it saw none.
    If the register changed since and the marks differ, nothing is saved (409
    register_changed); if they're the same (a resend), nothing is done twice. An offline
    register for another day sends no absence SMS: the news would come too late."""
    settings_ = AttendanceSettings.load()
    term = check_date(day, session, settings_)
    students = {s.pk: s for s in roster(school_class, day)}
    given = {m["student"].pk: m for m in marks}
    strangers = [m["student"] for m in marks if m["student"].pk not in students]
    if strangers:
        raise ApiError(
            f"{strangers[0].short_name} isn’t in {school_class.name} on that day.",
            code="not_in_class",
        )
    if submit:
        missing = [s for pk, s in students.items() if pk not in given]
        if missing:
            raise ApiError(
                f"Mark every student before submitting ({len(missing)} not marked yet).",
                code="unmarked",
                extra={"unmarked": len(missing)},
            )

    with atomic():
        register = (
            Register.objects.select_for_update()
            .filter(school_class=school_class, date=day, session=session)
            .first()
        )
        if base is not UNCHECKED and register is not None:
            moved = base is None or register.updated_at > base + SYNC_TOLERANCE
            unchanged = same_marks(register, list(given.values()))
            if unchanged and (register.status == SUBMITTED or not submit):
                return {"register": register, "sms_queued": 0, "unchanged": True}
            if moved and not unchanged:
                raise Conflict(
                    "This register was changed after you took it on this device. Choose which "
                    "marks to keep.",
                    code="register_changed",
                    extra={"updated_at": register.updated_at.isoformat()},
                )
        if register is not None and register.status == SUBMITTED:
            if not rules.can_change(
                timezone.localtime(register.submitted_at).date(),
                timezone.localdate(),
                window_days=settings_.change_window_days,
                whole_school=account.role.data_scope == "all",
            ):
                raise Conflict(
                    f"This register was submitted more than {settings_.change_window_days} "
                    "days ago. Ask an admin to change it.",
                    code="register_locked",
                )
            if not submit:
                raise Conflict(
                    "This register is already submitted. Submit it again to save your changes.",
                    code="already_submitted",
                )
        if offline and day != timezone.localdate():
            send_sms = False
        was_submitted = register is not None and register.status == SUBMITTED
        if register is None:
            register = Register.objects.create(
                school_class=school_class,
                date=day,
                session=session,
                term=term,
                taken_by=account.user,
            )
        existing = {m.student_id: m for m in register.marks.all()}
        changed = 0
        for pk, item in given.items():
            mark = existing.get(pk)
            if mark is None:
                Mark.objects.create(
                    register=register,
                    student_id=pk,
                    status=item["status"],
                    note=item.get("note", "")[:200],
                )
                changed += 1
            elif (mark.status, mark.note) != (item["status"], item.get("note", "")):
                mark.status, mark.note = item["status"], item.get("note", "")[:200]
                mark.save(update_fields=["status", "note", "updated_at"])
                changed += 1
        if submit:
            register.status = SUBMITTED
            register.submitted_at = register.submitted_at or timezone.now()
            register.taken_by = register.taken_by or account.user
        register.save()

        texts = 0
        if submit:
            texts = _tell_guardians(school, register, send_sms=send_sms)
        if submit:
            figures = _summary([{"status": m["status"]} for m in given.values()])
            record_event(
                "attendance.register_changed" if was_submitted else "attendance.register_submitted",
                actor=account.user,
                target=register,
                summary=f"{register} · {figures['present']} present, {figures['absent']} "
                f"absent, {figures['late']} late, {figures['excused']} excused"
                + (f" · {changed} changed" if was_submitted else "")
                + (f" · {texts} SMS" if texts else ""),
                request=request,
            )
    return {"register": register, "sms_queued": texts}


def mark_all_present(school_class: SchoolClass, day: date, session: str, *, account) -> None:
    """ "Mark all present": students without a mark become Present (a draft)."""
    settings_ = AttendanceSettings.load()
    term = check_date(day, session, settings_)
    with atomic():
        register = find(school_class, day, session)
        if register is not None and register.status == SUBMITTED:
            raise Conflict("This register is already submitted.", code="already_submitted")
        if register is None:
            register = Register.objects.create(
                school_class=school_class,
                date=day,
                session=session,
                term=term,
                taken_by=account.user,
            )
        marked = set(register.marks.values_list("student_id", flat=True))
        Mark.objects.bulk_create(
            [
                Mark(register=register, student=s, status=rules.PRESENT)
                for s in roster(school_class, day)
                if s.pk not in marked
            ]
        )


def primary_guardians(student_ids) -> dict:
    """student id → their primary guardian's link (else the first linked), with a phone."""
    found = {}
    for link in (
        StudentGuardian.objects.select_related("guardian__account__user", "guardian__account__role")
        .filter(student__in=student_ids)
        .order_by("-is_primary", "created_at")
    ):
        if link.guardian.phone:
            found.setdefault(link.student_id, link)
    return found


def _tell_guardians(school, register: Register, *, send_sms: bool) -> int:
    """Each absent student's primary guardian hears once per register, whatever happens
    after (the keys repeat). The words come from the "Student absent" template; a guardian with
    a portal account gets the channels they chose, others an SMS. The register's "Send SMS"
    box decides SMS and email; the in-app notice always goes. Returns the SMS queued."""
    from apps.access.tasks import send_school_sms
    from apps.communication.services import notify as notifier
    from apps.communication.services import templates
    from apps.notifications.events import STUDENT_ABSENT

    absent = list(register.marks.filter(status=rules.ABSENT).select_related("student"))
    links = primary_guardians([m.student_id for m in absent])
    texts = 0
    for mark in absent:
        link = links.get(mark.student_id)
        if link is None:
            continue
        student = mark.student
        values = {
            "student_first_name": student.first_name,
            "student_name": student.short_name,
            "class": register.school_class.name,
            "date": f"{register.date:%d %b %Y}",
        }
        sms = templates.text_for(school, "student_absent", "sms", values) if send_sms else None
        account = link.guardian.account
        dedupe = f"absent:{register.public_id}:{student.public_id}"
        if account is not None and account.status == "active":
            app = templates.text_for(school, "student_absent", "app", values)
            email_text = templates.text_for(school, "student_absent", "email", values)
            delivery = notifier.notify(
                school,
                STUDENT_ABSENT,
                accounts=[account],
                title=app or f"{student.first_name} was marked absent",
                body=f"{register.school_class.name} · {register.get_session_display()} register",
                link=f"/students/{student.public_id}",
                dedupe=dedupe,
                sms_text=sms,
                email=(templates.subject_for(school, "student_absent", values), email_text)
                if send_sms and email_text
                else None,
            )
            texts += delivery.sms
        elif sms:
            key = f"attendance:{register.public_id}:{student.public_id}"
            to = link.guardian.phone
            on_commit(
                lambda to=to, sms=sms, key=key: send_school_sms.delay(
                    school.pk, [to], sms, "attendance.absent", key, False
                )
            )
            texts += 1
    return texts


# --- today (teacher dashboard) -----------------------------------------------------------------


def due_today(account, *, today: date | None = None) -> dict:
    """The registers for today in the person's classes: class teachers' own classes first."""
    today = today or timezone.localdate()
    settings_ = AttendanceSettings.load()
    term = term_on(today)
    problem = rules.date_problem(
        today, today=today, term=term_dates(term), school_days=school_days()
    )
    if problem:
        return {"date": today, "school_day": False, "reason": problem, "registers": []}
    classes = list(classes_for(account))
    registers = {
        (r.school_class_id, r.session): r
        for r in Register.objects.filter(date=today, school_class__in=classes).annotate(
            present=Count("marks", filter=Q(marks__status__in=[rules.PRESENT, rules.LATE])),
            marked=Count("marks"),
        )
    }
    rows = []
    for school_class in classes:
        size = len(roster(school_class, today))
        for session in settings_.session_keys:
            register = registers.get((school_class.pk, session))
            rows.append(
                {
                    "school_class": {"id": str(school_class.public_id), "name": school_class.name},
                    "session": session,
                    "status": register.status if register else "not_started",
                    "present": register.present if register else None,
                    "students": size,
                    "is_class_teacher": school_class.class_teacher_id == account.pk,
                }
            )
    return {"date": today, "school_day": True, "registers": rows}


# --- figures ------------------------------------------------------------------------------------


def submitted_marks(term: Term, *, start: date | None = None, end: date | None = None):
    queryset = Mark.objects.filter(
        register__term=term, register__status=SUBMITTED, register__deleted_at__isnull=True
    )
    if start:
        queryset = queryset.filter(register__date__gte=start)
    if end:
        queryset = queryset.filter(register__date__lte=end)
    return queryset


def rates_by_student(marks) -> dict[int, dict]:
    """student id → {counts, rate, days absent}."""
    per = {}
    for row in marks.values("student_id", "status").annotate(n=Count("id")):
        per.setdefault(row["student_id"], {s: 0 for s in rules.STATUSES})[row["status"]] = row["n"]
    return {pk: {"counts": counts, "rate": rules.rate(counts)} for pk, counts in per.items()}


def rate_for(students, term: Term | None) -> float | None:
    """The average for a set of students this term (Students list, class detail)."""
    if term is None:
        return None
    counts = dict(
        submitted_marks(term)
        .filter(student__in=students)
        .values_list("status")
        .annotate(n=Count("id"))
    )
    return rules.rate(counts)


def student_summary(student: Student, term: Term) -> dict:
    settings_ = AttendanceSettings.load()
    marks = submitted_marks(term).filter(student=student)
    counts = {s: 0 for s in rules.STATUSES}
    counts.update(dict(marks.values_list("status").annotate(n=Count("id"))))
    recent = (
        marks.exclude(status=rules.PRESENT)
        .select_related("register")
        .order_by("-register__date")[:20]
    )
    return {
        "term": {"id": str(term.public_id), "name": term.name},
        "counts": counts,
        "rate": rules.rate(counts),
        "days_absent": rules.days_lost(counts[rules.ABSENT], settings_.registers_per_day),
        "recent": [
            {
                "date": m.register.date,
                "session": m.register.session,
                "status": m.status,
                "note": m.note,
            }
            for m in recent
        ],
    }


PERIODS = {
    "this_week": "This week",
    "this_month": "This month",
    "this_term": "This term",
    "custom": "Custom",
}


def period_dates(period: str, term: Term, *, start=None, end=None, today=None):
    today = today or timezone.localdate()
    if period == "this_week":
        return today - timedelta(days=today.weekday()), today
    if period == "this_month":
        return today.replace(day=1), today
    if period == "custom":
        if not start or not end or start > end:
            raise ApiError("Choose a start and end date.", code="invalid_period")
        return start, end
    return term.starts_on, min(today, term.ends_on)


def report(
    account,
    term: Term,
    *,
    period: str = "this_term",
    level=None,
    school_class=None,
    start=None,
    end=None,
) -> dict:
    """Screen 06/13: the four figures, weekly and weekday charts, and who needs follow-up."""
    settings_ = AttendanceSettings.load()
    start, end = period_dates(period, term, start=start, end=end)
    classes = classes_for(account)
    if level is not None:
        classes = classes.filter(level=level)
    if school_class is not None:
        classes = classes.filter(pk=school_class.pk)
    marks = submitted_marks(term, start=start, end=end).filter(register__school_class__in=classes)
    rows = [
        (r["register__date"], r["status"], r["n"])
        for r in marks.values("register__date", "status").annotate(n=Count("id"))
    ]
    figures = rules.summarise(
        rows, term_start=term.starts_on, registers_per_day=settings_.registers_per_day
    )
    per_student = rates_by_student(marks)
    below = sorted(
        (
            (pk, v)
            for pk, v in per_student.items()
            if v["rate"] is not None and v["rate"] < settings_.follow_up_below
        ),
        key=lambda item: item[1]["rate"],
    )
    students = Student.objects.in_bulk([pk for pk, _ in below])
    below = [(pk, v) for pk, v in below if pk in students]
    class_names = {
        e.student_id: e.school_class.name
        for e in Enrollment.objects.select_related("school_class__level").filter(
            year=term.year, student_id__in=students
        )
    }
    primary = {
        link.student_id: link.guardian
        for link in StudentGuardian.objects.select_related("guardian")
        .filter(student_id__in=students)
        .order_by("student_id", "-is_primary", "created_at")
        .distinct("student_id")
    }
    return {
        "term": {"id": str(term.public_id), "name": term.name},
        "period": {"key": period, "label": PERIODS.get(period, period), "start": start, "end": end},
        "target_rate": settings_.target_rate,
        "follow_up_below": settings_.follow_up_below,
        **figures,
        "below_count": len(below),
        "below": [
            {
                "student": {
                    "id": str(students[pk].public_id),
                    "full_name": students[pk].short_name,
                    "admission_number": students[pk].admission_number,
                },
                "school_class": class_names.get(pk, ""),
                "days_absent": rules.days_lost(
                    v["counts"][rules.ABSENT], settings_.registers_per_day
                ),
                "rate": v["rate"],
                "guardian": {
                    "name": primary[pk].full_name,
                    "phone": format_ghana_phone(primary[pk].phone),
                }
                if pk in primary
                else None,
            }
            for pk, v in below[:200]
        ],
    }


def class_students(school_class: SchoolClass, term: Term) -> list[dict]:
    """Class detail → attendance column."""
    rates = rates_by_student(submitted_marks(term).filter(register__school_class=school_class))
    return [
        {"student": str(s.public_id), "rate": rates.get(s.pk, {}).get("rate")}
        for s in roster(school_class, min(timezone.localdate(), term.ends_on))
    ]


def save_settings(data: dict, *, by=None, request=None) -> AttendanceSettings:
    record = AttendanceSettings.load()
    for field in (
        "sessions",
        "target_rate",
        "follow_up_below",
        "sms_absent_default",
        "change_window_days",
    ):
        if field in data:
            setattr(record, field, data[field])
    if record.follow_up_below > record.target_rate:
        raise ApiError(
            "The follow-up line can’t be above the target.",
            code="invalid",
            extra={"follow_up_below": ["Keep it at or below the target."]},
        )
    with atomic():
        record.save()
        record_event(
            "attendance.settings_saved",
            actor=by,
            summary=f"{record.get_sessions_display()} · target {record.target_rate}% · "
            f"follow up below {record.follow_up_below}%",
            request=request,
        )
    return record

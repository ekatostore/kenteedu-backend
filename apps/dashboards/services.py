"""The four dashboards (screens 04/01–05), read from the other apps. Each widget is only
built when the person's role may see it and its module is on; the response says which
widgets it has, so the app never shows an empty card it isn't allowed to fill."""

from datetime import date, datetime

from django.db.models import Avg, Count, F
from django.utils import timezone

from apps.academics.models import GradeLevel, SchoolClass, Term
from apps.access import permissions as catalogue
from apps.core.errors import ApiError

from . import rules

RECENT = 4


# --- shared -----------------------------------------------------------------------------------


def _can(account, module: str, action: str, enabled) -> bool:
    if not catalogue.module_enabled(module, enabled):
        return False
    return action in account.permission_map().get(module, [])


def _term(now: datetime) -> Term | None:
    from apps.timetable.services import term_for

    try:
        return term_for(today=now.date())
    except ApiError:
        return None


def _header(term: Term | None, now: datetime) -> dict:
    return {
        "date": now.date(),
        "term": (
            {"id": str(term.public_id), "name": term.name, "year": term.year.short_name}
            if term
            else None
        ),
    }


def _announcements(account, limit: int = 3) -> list[dict]:
    from apps.communication.services.announcements import feed

    return [
        {
            "id": str(a.public_id),
            "title": a.title,
            "by": a.author_label or (a.author.full_name if a.author else ""),
            "sent_at": a.sent_at,
        }
        for a in feed(account)[:limit]
    ]


def _coming_up(account, now: datetime, limit: int = 3) -> list[dict]:
    from apps.academics.services.calendar import coming_up

    return coming_up(account, today=now.date(), limit=limit)


def _today_marks(day: date):
    from apps.attendance.models import Mark

    return Mark.objects.filter(
        register__date=day, register__status="submitted", register__session="morning"
    )


def _counts(marks) -> dict:
    from apps.attendance import rules as attendance_rules

    counts = {s: 0 for s in attendance_rules.STATUSES}
    counts.update(dict(marks.values_list("status").annotate(n=Count("id"))))
    return counts


def _rate(counts: dict) -> float | None:
    from apps.attendance import rules as attendance_rules

    return attendance_rules.rate(counts)


def _students(year=None):
    from apps.people.models import Student

    return Student.objects.filter(status=Student.Status.ACTIVE)


# --- admin (whole-school staff) ----------------------------------------------------------------


def _attendance_by_stage(now: datetime, account=None) -> list[dict]:
    from apps.attendance.models import Mark
    from apps.campuses.services import limit_classes

    monday, sunday = rules.week_of(now.date())
    marks = Mark.objects.filter(
        register__date__range=(monday, min(sunday, now.date())), register__status="submitted"
    )
    if account is not None:
        marks = limit_classes(account, marks, "register__school_class")
    groups: dict[str, dict] = {}
    order: dict[str, int] = {}
    for level in GradeLevel.objects.all():
        label = level.stage or level.name
        order.setdefault(label, level.position)
        rows = dict(
            marks.filter(register__school_class__level=level)
            .values_list("status")
            .annotate(n=Count("id"))
        )
        bucket = groups.setdefault(label, {})
        for status, n in rows.items():
            bucket[status] = bucket.get(status, 0) + n
    result = []
    for label, counts in groups.items():
        rate = _rate({**{k: 0 for k in ("present", "late", "absent", "excused")}, **counts})
        if rate is not None:
            result.append({"stage": label, "rate": rate})
    return sorted(result, key=lambda r: order[r["stage"]])


def _fees(term: Term, students=None) -> dict:
    from apps.fees.models import Invoice
    from apps.fees.services import reports

    data = reports.overview(term, students=students)
    issued = Invoice.objects.filter(term=term, state=Invoice.State.ISSUED)
    if students is not None:
        issued = issued.filter(student__in=students)
    issued = list(issued.values_list("total", "paid"))
    return {
        "collected": f"{data['collected']:.2f}",
        "expected": f"{data['expected']:.2f}",
        "rate": data["collected_rate"],
        **rules.fee_buckets(issued),
    }


def _recent_admissions(account=None) -> list[dict]:
    from apps.attendance.services import primary_guardians
    from apps.campuses.services import limit_students
    from apps.people.models import Enrollment, Student

    everyone = Student.objects.all()
    if account is not None:
        everyone = limit_students(account, everyone)
    found = list(everyone.order_by("-admission_date", "-created_at")[:RECENT])
    guardians = primary_guardians([s.pk for s in found])
    classes = {
        e.student_id: e.school_class.name
        for e in Enrollment.objects.select_related("school_class__level")
        .filter(student__in=found, left_on__isnull=True)
        .order_by("year__starts_on")
    }
    return [
        {
            "id": str(s.public_id),
            "full_name": s.full_name,
            "admission_number": s.admission_number,
            "class_name": classes.get(s.pk, ""),
            "guardian": guardians[s.pk].guardian.full_name if s.pk in guardians else "",
            "status": s.status,
            "status_label": "Enrolled"
            if s.status == Student.Status.ACTIVE
            else s.get_status_display(),
            "admitted_on": s.admission_date,
        }
        for s in found
    ]


def _academic_tasks(term: Term) -> list[dict]:
    from apps.academics.models import ClassSubject
    from apps.exams.models import GradeSheet, ReportCard
    from apps.timetable.models import Timetable
    from apps.timetable.services import LIVE, problems

    pairs = (
        ClassSubject.objects.filter(school_class__enrollments__year=term.year).distinct().count()
    )
    done = GradeSheet.objects.filter(
        term=term, status__in=[GradeSheet.Status.SUBMITTED, GradeSheet.Status.APPROVED]
    ).count()
    published = ReportCard.objects.filter(term=term, status=ReportCard.Status.PUBLISHED).count()
    students = _students().filter(enrollments__year=term.year).distinct().count()
    conflicts = sum(
        sum(1 for c in problems(t)["conflicts"] if c["kind"] != "no_teacher")
        for t in Timetable.objects.filter(term=term, status__in=LIVE)
    )
    graded = rules.percent(done, pairs, places=0)
    cards = rules.percent(published, students, places=0)
    return [
        {
            "key": "results",
            "label": "Results submitted",
            "badge": f"{graded:.0f}% submitted" if graded is not None else "Nothing yet",
            "state": "done" if graded == 100 else "in_progress" if done else "not_started",
        },
        {
            "key": "report_cards",
            "label": f"Report cards — {term.name}",
            "badge": f"{cards:.0f}% published"
            if published and cards is not None
            else "Not started",
            "state": "done" if cards == 100 else "in_progress" if published else "not_started",
        },
        {
            "key": "timetable",
            "label": "Timetable conflicts",
            "badge": f"{conflicts} to resolve" if conflicts else "None",
            "state": "attention" if conflicts else "done",
        },
    ]


def _optional_modules(enabled) -> list[dict]:
    """ "Add more when ready": the optional modules, with whether each is on."""
    return [
        {"key": m.optional, "label": m.label, "on": m.optional in enabled}
        for m in catalogue.MODULES
        if m.optional
    ]


def admin(account, school, now: datetime) -> dict:
    """Multi-Campus: the figures follow the campuses in force (the switcher, or the
    person's own campuses)."""
    from apps.campuses import services as campuses
    from apps.people.models import Staff

    enabled = school.enabled_modules
    campus_ids = campuses.limits(account)
    term = _term(now)
    staff = Staff.objects.filter(account=account).first()
    first = staff.first_name if staff else account.user.full_name.split(" ")[0]
    last = staff.last_name if staff else account.user.full_name.split(" ")[-1]
    students = campuses.limit_students(account, _students())
    total = students.count()
    today = _counts(
        campuses.limit_classes(account, _today_marks(now.date()), "register__school_class")
    )
    staff_rows = campuses.limit_staff(account, Staff.objects.all())
    present = today["present"] + today["late"]
    widgets: dict = {
        "students": {
            "count": total,
            "new_this_term": students.filter(admission_date__gte=term.starts_on).count()
            if term
            else 0,
        },
        "present_today": {
            "rate": _rate(today),
            "present": present,
            "absent": today["absent"],
            "late": today["late"],
            "marked": sum(today.values()),
        },
        "staff": {
            "count": staff_rows.exclude(status=Staff.Status.FORMER).count(),
            "on_leave": staff_rows.filter(status=Staff.Status.ON_LEAVE).count(),
        },
    }
    if _can(account, "attendance", "view", enabled):
        widgets["attendance_by_stage"] = _attendance_by_stage(now, account)
    if term and _can(account, "fees", "view", enabled):
        widgets["fees"] = _fees(
            term, students=students.values("pk") if campus_ids is not None else None
        )
    else:
        widgets["classes"] = {
            "count": campuses.limit_classes(account, SchoolClass.objects.all()).count(),
            "grade_levels": GradeLevel.objects.count(),
        }
    if _can(account, "students", "view", enabled):
        widgets["recent_admissions"] = _recent_admissions(account)
    widgets["coming_up"] = _coming_up(account, now)
    from . import operations

    tiles = operations.office(account, enabled, now)
    if tiles:
        widgets["operations"] = tiles
    core_only = not any(m.optional in enabled for m in catalogue.MODULES if m.optional)
    if core_only:
        if term and _can(account, "exams", "view", enabled):
            widgets["academic_tasks"] = _academic_tasks(term)
        if _can(account, "settings", "edit", enabled):
            widgets["optional_modules"] = _optional_modules(enabled)
    chosen = campuses.Campus.objects.filter(pk__in=campus_ids) if campus_ids else []
    return {
        "kind": "admin",
        **_header(term, now),
        "campus": ", ".join(c.name for c in chosen) or None,
        "greeting": rules.admin_greeting(staff.title if staff else "", last, first),
        "summary": f"{present:,} of {total:,} students are in school today."
        if sum(today.values())
        else "No registers have been taken yet today.",
        "core_modules_only": core_only,
        "actions": [
            a
            for a, allowed in (
                ("take_attendance", _can(account, "attendance", "create", enabled)),
                ("new_admission", not core_only and _can(account, "students", "create", enabled)),
                (
                    "post_announcement",
                    core_only and _can(account, "announcements", "create", enabled),
                ),
            )
            if allowed
        ],
        "widgets": widgets,
    }


# --- teacher ----------------------------------------------------------------------------------


def _my_classes(account, staff, term: Term) -> list[dict]:
    from apps.academics.models import ClassSubject
    from apps.exams.models import Score
    from apps.people.services import scope

    led = set(SchoolClass.objects.filter(class_teacher=account).values_list("pk", flat=True))
    teaching: dict[int, list[str]] = {}
    subjects: dict[int, list[int]] = {}
    for a in ClassSubject.objects.select_related("subject").filter(teacher=staff):
        teaching.setdefault(a.school_class_id, []).append(a.subject.name)
        subjects.setdefault(a.school_class_id, []).append(a.subject_id)
    ids = sorted(led | set(teaching) | set(scope.class_ids_for(account)))
    rows = []
    for school_class in (
        SchoolClass.objects.select_related("level")
        .filter(pk__in=ids)
        .order_by("level__position", "section")
    ):
        size = (
            _students()
            .filter(
                enrollments__year=term.year,
                enrollments__school_class=school_class,
                enrollments__left_on__isnull=True,
            )
            .count()
        )
        scores = Score.objects.filter(
            assessment__term=term,
            value__isnull=False,
            student__enrollments__school_class=school_class,
            student__enrollments__year=term.year,
        )
        if school_class.pk in subjects:
            scores = scores.filter(subject_id__in=subjects[school_class.pk])
        average = scores.aggregate(a=Avg(F("value") * 100 / F("assessment__max_score")))["a"]
        role = (
            "Class teacher"
            if school_class.pk in led
            else " · ".join(teaching.get(school_class.pk, [])) or "Teaching"
        )
        rows.append(
            {
                "id": str(school_class.public_id),
                "name": school_class.name,
                "students": size,
                "role": role,
                "average": round(float(average), 0) if average is not None else None,
            }
        )
    return rows


def teacher(account, school, now: datetime) -> dict:
    from apps.attendance.services import due_today
    from apps.exams.models import ReportCard
    from apps.exams.services.reports import my_progress
    from apps.people.models import Staff
    from apps.timetable.services import today as todays_lessons

    enabled = school.enabled_modules
    term = _term(now)
    staff = Staff.objects.filter(account=account).first()
    first = staff.first_name if staff else account.user.full_name.split(" ")[0]
    last = staff.last_name if staff else account.user.full_name.split(" ")[-1]
    lessons = todays_lessons(staff, now=now)["lessons"] if staff else []
    registers = (
        due_today(account, today=now.date())
        if _can(account, "attendance", "view", enabled)
        else {"registers": []}
    )
    to_take = [r for r in registers["registers"] if r["status"] != "submitted"]
    taken = {r["school_class"]["id"] for r in registers["registers"] if r["status"] == "submitted"}
    for lesson in lessons:
        if lesson["state"] == "done" and lesson["school_class"]["id"] in taken:
            lesson["state"] = "attendance_taken"
    widgets: dict = {"todays_lessons": lessons}
    mine = _my_classes(account, staff, term) if term else []
    widgets["my_classes"] = mine
    widgets["my_students"] = {"count": sum(c["students"] for c in mine), "classes": len(mine)}
    led = next((r for r in registers["registers"] if r["is_class_teacher"]), None)
    if led:
        widgets["present_in_my_class"] = {
            "present": led["present"],
            "students": led["students"],
            "class_name": led["school_class"]["name"],
            "status": led["status"],
        }
    if term and _can(account, "exams", "view", enabled):
        progress = my_progress(account, term)
        widgets["grading_progress"] = progress[:5]
        remaining = [
            (p["students"] - p["scored"], p) for p in progress if p["students"] > p["scored"]
        ]
        worst = max(remaining, key=lambda x: x[0]) if remaining else None
        widgets["to_grade"] = {
            "count": sum(n for n, _ in remaining),
            "assessment": worst[1]["assessment"]["name"] if worst else None,
            "class_name": worst[1]["school_class"]["name"] if worst else None,
        }
        mine_led = SchoolClass.objects.filter(class_teacher=account)
        pupils = (
            _students()
            .filter(
                enrollments__year=term.year,
                enrollments__school_class__in=mine_led,
                enrollments__left_on__isnull=True,
            )
            .distinct()
            .count()
        )
        written = (
            ReportCard.objects.filter(term=term, school_class__in=mine_led)
            .exclude(class_teacher_remark="")
            .count()
        )
        widgets["remarks_due"] = {"count": max(pupils - written, 0), "due_on": term.ends_on}
    if _can(account, "announcements", "view", enabled):
        widgets["announcements"] = _announcements(account)
    first_register = to_take[0]["school_class"] if to_take else None
    return {
        "kind": "teacher",
        **_header(term, now),
        "greeting": rules.teacher_greeting(staff.title if staff else "", last, first, now),
        "summary": rules.lessons_line(len(lessons), len(to_take)),
        "actions": [
            a
            for a in (
                {"key": "take_attendance", "class": first_register} if first_register else None,
                {"key": "open_gradebook"} if _can(account, "exams", "edit", enabled) else None,
            )
            if a
        ],
        "widgets": widgets,
    }


# --- parents and students ---------------------------------------------------------------------


def _current_class(student, term: Term | None):
    from apps.people.models import Enrollment

    found = Enrollment.objects.select_related("school_class__level").filter(
        student=student, left_on__isnull=True
    )
    if term:
        found = found.filter(year=term.year)
    enrollment = found.order_by("-year__starts_on").first()
    return enrollment.school_class if enrollment else None


def _results(account, student) -> dict | None:
    """The latest published report card (parents and students only see published ones)."""
    from apps.exams.services.reports import card, published_for

    record = published_for(account).filter(student=student).first()
    if record is None:
        return None
    data = card(record.term, student)
    return {
        "term": data["term"],
        "average": data["average"],
        "position": data["position"],
        "subjects": [
            {
                "subject": s["subject"].name,
                "class_score": s["class_part"],
                "exam": s["exam_part"],
                "total": s["total"],
                "grade": s["grade"],
            }
            for s in data["subjects"]
        ],
        "weights": data["weights"],
    }


def _attendance(student, term: Term | None) -> dict | None:
    from apps.attendance.services import student_summary

    if term is None:
        return None
    summary = student_summary(student, term)
    return {"rate": summary["rate"], "days_absent": summary["days_absent"]}


def _child_fees(student, term: Term | None) -> dict | None:
    from apps.fees.models import Invoice

    invoice = (
        Invoice.objects.filter(student=student, state=Invoice.State.ISSUED)
        .order_by("-term__starts_on")
        .first()
    )
    if invoice is None:
        return None
    return {
        "invoice": str(invoice.public_id),
        "number": invoice.number,
        "balance": f"{invoice.balance:.2f}",
        "total": f"{invoice.total:.2f}",
        "paid": f"{invoice.paid:.2f}",
        "due_on": invoice.due_on,
    }


def _latest_message(account) -> dict | None:
    from apps.communication.services.chat import describe, mine

    for conversation in mine(account)[:10]:
        if conversation.last_sender and conversation.last_sender != account.pk:
            from apps.access.models import SchoolAccount

            sender = (
                SchoolAccount.objects.select_related("user")
                .filter(pk=conversation.last_sender)
                .first()
            )
            return {
                "conversation": str(conversation.public_id),
                "from": sender.user.full_name if sender else "",
                "from_role": describe(sender) if sender else "",
                "body": conversation.last_body or "",
                "at": conversation.last_message_at,
            }
    return None


def parent(account, school, now: datetime, *, child_id=None) -> dict:
    from apps.people.services import scope

    enabled = school.enabled_modules
    term = _term(now)
    children = list(scope.students_for(account).filter(status="active").order_by("first_name"))
    chosen = next(
        (c for c in children if str(c.public_id) == str(child_id)),
        children[0] if children else None,
    )
    first = account.user.full_name.split(" ")[0]
    widgets: dict = {}
    if chosen:
        if _can(account, "attendance", "view", enabled):
            widgets["attendance"] = _attendance(chosen, term)
        if _can(account, "report_cards", "view", enabled) or _can(
            account, "exams", "view", enabled
        ):
            widgets["results"] = _results(account, chosen)
        if _can(account, "fees", "view", enabled):
            widgets["fees"] = _child_fees(chosen, term)
        from . import operations

        tiles = operations.child(account, chosen, enabled, now)
        if tiles:
            widgets["operations"] = tiles
    widgets["calendar"] = _coming_up(account, now)
    if _can(account, "messages", "view", enabled):
        widgets["latest_message"] = _latest_message(account)
    return {
        "kind": "parent",
        **_header(term, now),
        "greeting": rules.parent_greeting(first, now),
        "summary": "Here is how your children are doing this term."
        if len(children) > 1
        else "Here is how your child is doing this term.",
        "children": [
            {
                "id": str(c.public_id),
                "full_name": c.full_name,
                "class_name": (k.name if (k := _current_class(c, term)) else ""),
                "selected": c == chosen,
            }
            for c in children
        ],
        "widgets": widgets,
    }


def _student_lessons(student, term: Term | None, now: datetime) -> list[dict]:
    from apps.timetable.models import Lesson, Timetable

    if term is None:
        return []
    school_class = _current_class(student, term)
    timetable = Timetable.objects.filter(
        school_class=school_class, term=term, status=Timetable.Status.PUBLISHED
    ).first()
    if timetable is None:
        return []
    rows = (
        Lesson.objects.select_related("period", "assignment__subject", "assignment__teacher")
        .filter(timetable=timetable, day=now.weekday())
        .order_by("period__position")
    )
    lessons, seen_next = [], False
    for lesson in rows:
        teacher = lesson.assignment.teacher
        state = rules.lesson_state(
            lesson.period.starts_at, lesson.period.ends_at, now.time(), first_upcoming=not seen_next
        )
        seen_next = seen_next or state == "next"
        lessons.append(
            {
                "starts_at": lesson.period.starts_at,
                "ends_at": lesson.period.ends_at,
                "subject": lesson.assignment.subject.name,
                "teacher": (f"{teacher.title} {teacher.last_name}".strip() if teacher else ""),
                "room": lesson.room or school_class.room,
                "state": state,
            }
        )
    return lessons


def _upcoming_exams(student, term: Term | None, now: datetime, limit: int = 3) -> list[dict]:
    from apps.exams.models import ExamPaper

    school_class = _current_class(student, term)
    if school_class is None:
        return []
    papers = (
        ExamPaper.objects.select_related("subject", "assessment")
        .filter(
            assessment__timetable_published_at__isnull=False,
            date__gte=now.date(),
            levels=school_class.level,
        )
        .order_by("date", "starts_at")[:limit]
    )
    return [
        {
            "subject": p.subject.name,
            "assessment": p.assessment.name,
            "date": p.date,
            "starts_at": p.starts_at,
            "venue": p.venue,
        }
        for p in papers
    ]


def student(account, school, now: datetime) -> dict:
    from apps.people.services import scope

    enabled = school.enabled_modules
    term = _term(now)
    me = scope.students_for(account).first()
    if me is None:
        raise ApiError("This account isn’t linked to a student.", code="no_student")
    lessons = _student_lessons(me, term, now)
    upcoming = next((x for x in lessons if x["state"] in ("now", "next")), None)
    exams = _upcoming_exams(me, term, now)
    widgets: dict = {"today": lessons}
    if _can(account, "attendance", "view", enabled):
        widgets["attendance"] = _attendance(me, term)
    widgets["results"] = _results(account, me)
    widgets["upcoming_exams"] = exams
    if _can(account, "announcements", "view", enabled):
        widgets["announcements"] = _announcements(account, limit=2)
    school_class = _current_class(me, term)
    return {
        "kind": "student",
        **_header(term, now),
        "greeting": rules.student_greeting(me.first_name),
        "summary": rules.next_lesson_line(upcoming, now) if upcoming else None,
        "class_name": school_class.name if school_class else "",
        "widgets": widgets,
    }


def for_account(account, school, *, child_id=None, now: datetime | None = None) -> dict:
    now = timezone.localtime(now) if now else timezone.localtime()
    kind = account.role.kind
    if kind == "parent":
        return parent(account, school, now, child_id=child_id)
    if kind == "student":
        return student(account, school, now)
    if account.role.data_scope == "all":
        return admin(account, school, now)
    return teacher(account, school, now)

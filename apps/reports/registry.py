"""The reports on Reports & analytics (screen 04/06). Each declares the permission it needs
(the module's export right) and what it takes; builders follow the reader's data scope, so a
teacher's class list only has their classes.

A builder returns a Table (CSV) or, for printable reports, PDF bytes.
"""

from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from django.db.models import Count, Sum
from django.utils import timezone

from apps.academics.models import SchoolClass, Term

SECTIONS = {
    "students": "Students",
    "academics": "Academics",
    "attendance": "Attendance",
    "finance": "Finance",
}


@dataclass
class Table:
    header: list[str]
    rows: list[list]
    name: str


@dataclass(frozen=True)
class Report:
    key: str
    section: str
    title: str
    description: str
    module: str  # needs <module>.export
    build: object
    formats: tuple[str, ...] = ("csv",)
    params: tuple[str, ...] = ("term",)
    needs_class: bool = False


@dataclass
class Context:
    account: object
    term: Term
    params: dict
    today: date = field(default_factory=timezone.localdate)

    @property
    def whole_school(self) -> bool:
        return self.account.role.data_scope == "all"

    def students(self):
        from apps.people.services import scope

        return scope.students_for(self.account)

    def classes(self, *, led: bool = False):
        """The classes in reach: for a teacher, those they lead or teach in; with led=True
        (attendance, and results across every subject), only those they're class teacher of."""
        from apps.campuses.services import limit_classes
        from apps.people.services import scope

        found = limit_classes(
            self.account, SchoolClass.objects.select_related("level", "class_teacher__user")
        )
        if not self.whole_school:
            ids = scope.led_class_ids(self.account) if led else scope.class_ids_for(self.account)
            found = found.filter(pk__in=ids)
        chosen = self.params.get("class")
        if chosen:
            found = found.filter(public_id=chosen)
        return list(found.order_by("level__position", "section"))


def _slug(text: str) -> str:
    return "".join(c if c.isalnum() else "-" for c in text.lower()).strip("-")


def _roster(ctx: Context, school_class: SchoolClass):
    from apps.people.models import Student

    return list(
        ctx.students()
        .filter(
            status=Student.Status.ACTIVE,
            enrollments__year=ctx.term.year,
            enrollments__school_class=school_class,
            enrollments__left_on__isnull=True,
        )
        .distinct()
        .order_by("last_name", "first_name")
    )


# --- students -----------------------------------------------------------------------------------


def enrolment(ctx: Context) -> Table:
    rows = []
    totals = Counter()
    for school_class in ctx.classes():
        pupils = _roster(ctx, school_class)
        genders = Counter(p.gender for p in pupils)
        rows.append(
            [
                school_class.level.stage or school_class.level.name,
                school_class.level.name,
                school_class.name,
                genders.get("male", 0),
                genders.get("female", 0),
                len(pupils),
                school_class.capacity or "",
            ]
        )
        totals.update(
            {"male": genders.get("male", 0), "female": genders.get("female", 0), "all": len(pupils)}
        )
    rows.append(["", "", "All classes", totals["male"], totals["female"], totals["all"], ""])
    return Table(
        ["Stage", "Level", "Class", "Boys", "Girls", "Total", "Capacity"],
        rows,
        f"enrolment-{_slug(ctx.term.year.name)}",
    )


def admissions_leavers(ctx: Context) -> Table:
    from apps.people.services.students import LEFT_LABELS

    whole_year = ctx.params.get("period") == "year"
    start = ctx.term.year.starts_on if whole_year else ctx.term.starts_on
    end = ctx.term.year.ends_on if whole_year else ctx.term.ends_on
    students = ctx.students()
    rows = []
    for s in students.filter(admission_date__range=(start, end)).order_by("admission_date"):
        rows.append([s.admission_date, "Admitted", s.full_name, s.admission_number, "", ""])
    for s in students.filter(left_on__range=(start, end)).order_by("left_on"):
        rows.append(
            [
                s.left_on,
                "Left",
                s.full_name,
                s.admission_number,
                s.get_status_display(),
                LEFT_LABELS.get(s.leaving_reason, ""),
            ]
        )
    rows.sort(key=lambda r: r[0])
    period = ctx.term.year.name if whole_year else f"{ctx.term.year.short_name} {ctx.term.name}"
    return Table(
        ["Date", "Change", "Student", "Admission no.", "Status", "Reason"],
        rows,
        f"admissions-and-leavers-{_slug(period)}",
    )


def _class_list_rows(ctx: Context, school_class: SchoolClass) -> list[list]:
    from apps.attendance.services import primary_guardians
    from apps.core.ghana import format_ghana_phone

    pupils = _roster(ctx, school_class)
    guardians = primary_guardians([p.pk for p in pupils])
    rows = []
    for number, p in enumerate(pupils, start=1):
        link = guardians.get(p.pk)
        rows.append(
            [
                number,
                p.full_name,
                p.admission_number,
                p.get_gender_display(),
                link.guardian.full_name if link else "",
                format_ghana_phone(link.guardian.phone) if link and link.guardian.phone else "",
            ]
        )
    return rows


CLASS_LIST_HEADER = ["No.", "Student", "Admission no.", "Gender", "Guardian", "Guardian phone"]


def class_lists(ctx: Context):
    classes = ctx.classes()
    if ctx.params.get("format") == "pdf":
        from .pdf import class_lists_pdf

        return class_lists_pdf(ctx, [(c, _class_list_rows(ctx, c)) for c in classes])
    rows = [[c.name, *row] for c in classes for row in _class_list_rows(ctx, c)]
    return Table(["Class", *CLASS_LIST_HEADER], rows, "class-lists")


# --- academics ---------------------------------------------------------------------------------


def _results(ctx: Context, school_class: SchoolClass) -> dict:
    from apps.exams.services.reports import class_results

    return class_results(ctx.term, school_class)


def class_performance(ctx: Context) -> Table:
    from apps.academics.models import ClassSubject

    rows = []
    for school_class in ctx.classes(led=True):
        results = _results(ctx, school_class)
        teachers = {
            a.subject_id: a.teacher
            for a in ClassSubject.objects.select_related("teacher").filter(
                school_class=school_class
            )
        }
        for subject in results["subject_list"]:
            totals = [
                (s["total"], student)
                for student in results["students"]
                for s in results["subjects"].get(student.pk, [])
                if s["subject"].pk == subject.pk and s["total"] is not None
            ]
            values = [t for t, _ in totals]
            best = max(totals, key=lambda x: x[0]) if totals else None
            teacher = teachers.get(subject.pk)
            rows.append(
                [
                    school_class.name,
                    subject.name,
                    f"{teacher.first_name} {teacher.last_name}" if teacher else "",
                    len(values),
                    round(sum(values) / len(values), 1) if values else "",
                    max(values) if values else "",
                    min(values) if values else "",
                    best[1].full_name if best else "",
                ]
            )
        rows.append(
            [
                school_class.name,
                "Overall",
                "",
                len(results["averages"]),
                results["class_average"] if results["class_average"] is not None else "",
                "",
                "",
                "",
            ]
        )
    return Table(
        [
            "Class",
            "Subject",
            "Teacher",
            "Students graded",
            "Average",
            "Highest",
            "Lowest",
            "Top student",
        ],
        rows,
        f"class-performance-{_slug(ctx.term.year.short_name + '-' + ctx.term.name)}",
    )


def subject_analysis(ctx: Context) -> Table:
    from apps.academics.models import ClassSubject
    from apps.exams.services import common

    grades_seen: list[str] = []
    data = []
    for school_class in ctx.classes(led=True):
        results = _results(ctx, school_class)
        scale = common.scale_for(school_class)
        for band in common.bands(scale):
            if band.grade not in grades_seen:
                grades_seen.append(band.grade)
        teachers = {
            a.subject_id: a.teacher
            for a in ClassSubject.objects.select_related("teacher").filter(
                school_class=school_class
            )
        }
        for subject in results["subject_list"]:
            entries = [
                s
                for student in results["students"]
                for s in results["subjects"].get(student.pk, [])
                if s["subject"].pk == subject.pk and s["grade"]
            ]
            counts = Counter(s["grade"] for s in entries)
            values = [s["total"] for s in entries if s["total"] is not None]
            teacher = teachers.get(subject.pk)
            data.append(
                (
                    [
                        subject.name,
                        f"{teacher.first_name} {teacher.last_name}" if teacher else "",
                        school_class.name,
                    ],
                    counts,
                    round(sum(values) / len(values), 1) if values else "",
                )
            )
    rows = [
        [*head, *[counts.get(g, 0) for g in grades_seen], average]
        for head, counts, average in sorted(data, key=lambda d: (d[0][0], d[0][1]))
    ]
    return Table(
        ["Subject", "Teacher", "Class", *[f"Grade {g}" for g in grades_seen], "Average"],
        rows,
        f"subject-analysis-{_slug(ctx.term.year.short_name + '-' + ctx.term.name)}",
    )


def broadsheet(ctx: Context) -> Table:
    [school_class] = ctx.classes(led=True)[:1] or [None]
    if school_class is None:
        return Table(["Student"], [], "broadsheet")
    results = _results(ctx, school_class)
    subjects = results["subject_list"]
    rows = []
    for student in sorted(
        results["students"], key=lambda s: (results["positions"].get(s.pk) or 10**6, s.last_name)
    ):
        marks = {s["subject"].pk: s for s in results["subjects"].get(student.pk, [])}
        row = [
            results["positions"].get(student.pk) or "",
            student.full_name,
            student.admission_number,
        ]
        for subject in subjects:
            entry = marks.get(subject.pk)
            row.append(entry["total"] if entry and entry["total"] is not None else "")
        row.append(results["averages"].get(student.pk) or "")
        rows.append(row)
    return Table(
        ["Position", "Student", "Admission no.", *[s.name for s in subjects], "Average"],
        rows,
        f"broadsheet-{_slug(school_class.name)}",
    )


# --- attendance ---------------------------------------------------------------------------------


def _attendance_rows(ctx: Context, *, below: float | None = None) -> list[list]:
    from apps.attendance.services import rates_by_student, submitted_marks

    rows = []
    for school_class in ctx.classes(led=True):
        pupils = _roster(ctx, school_class)
        marks = submitted_marks(ctx.term).filter(
            student__in=pupils, register__school_class=school_class
        )
        per = rates_by_student(marks)
        for p in pupils:
            found = per.get(p.pk)
            if found is None:
                continue
            rate = found["rate"]
            if below is not None and (rate is None or rate >= below):
                continue
            c = found["counts"]
            rows.append(
                [
                    school_class.name,
                    p.full_name,
                    p.admission_number,
                    c["present"],
                    c["late"],
                    c["absent"],
                    c["excused"],
                    f"{rate:.1f}" if rate is not None else "",
                ]
            )
    return rows


ATTENDANCE_HEADER = [
    "Class",
    "Student",
    "Admission no.",
    "Present",
    "Late",
    "Absent",
    "Excused",
    "Rate (%)",
]


def attendance_summary(ctx: Context) -> Table:
    return Table(
        ATTENDANCE_HEADER,
        _attendance_rows(ctx),
        f"attendance-{_slug(ctx.term.year.short_name + '-' + ctx.term.name)}",
    )


def chronic_absence(ctx: Context) -> Table:
    from apps.attendance.models import AttendanceSettings

    line = AttendanceSettings.load().follow_up_below
    rows = sorted(_attendance_rows(ctx, below=float(line)), key=lambda r: float(r[-1] or 0))
    return Table(ATTENDANCE_HEADER, rows, f"chronic-absence-below-{line}")


# --- finance ----------------------------------------------------------------------------------


def fee_collection(ctx: Context) -> Table:
    from apps.fees.models import Payment
    from apps.fees.rules import METHODS

    rows = (
        Payment.objects.filter(invoice__term=ctx.term, state=Payment.State.RECORDED)
        .filter(student__in=ctx.students().values("pk"))
        .values("paid_on", "method", "invoice__class_name")
        .annotate(count=Count("id"), amount=Sum("amount"))
        .order_by("paid_on", "method", "invoice__class_name")
    )
    table = [
        [
            r["paid_on"],
            METHODS.get(r["method"], r["method"]),
            r["invoice__class_name"],
            r["count"],
            f"{r['amount'] or Decimal(0):.2f}",
        ]
        for r in rows
    ]
    total = sum((Decimal(r[-1]) for r in table), Decimal(0))
    table.append(["", "", "Total", sum(r[3] for r in table), f"{total:.2f}"])
    return Table(
        ["Date", "Method", "Class", "Payments", "Amount (GHS)"],
        table,
        f"fee-collection-{_slug(ctx.term.year.short_name + '-' + ctx.term.name)}",
    )


def defaulters(ctx: Context) -> Table:
    from apps.fees.services import reports

    rows = reports.defaulters(ctx.term, {}, today=ctx.today, students=ctx.students().values("pk"))
    return Table(
        reports.DEFAULTERS_HEADER, list(reports.defaulters_csv_rows(rows, ctx.today)), "defaulters"
    )


def cash_book(ctx: Context) -> Table:
    from apps.fees.models import Payment
    from apps.fees.services import reports

    payments = (
        Payment.objects.select_related("invoice", "student", "received_by")
        .filter(invoice__term=ctx.term, student__in=ctx.students().values("pk"))
        .order_by("paid_on", "receipt_number")
    )
    return Table(
        reports.PAYMENTS_HEADER,
        list(reports.payments_csv_rows(payments)),
        f"cash-book-{_slug(ctx.term.year.short_name + '-' + ctx.term.name)}",
    )


REPORTS: dict[str, Report] = {
    r.key: r
    for r in (
        Report(
            "enrolment",
            "students",
            "Enrolment summary",
            "By level, class and gender",
            "students",
            enrolment,
        ),
        Report(
            "admissions_leavers",
            "students",
            "New admissions & leavers",
            "Term or year",
            "students",
            admissions_leavers,
            params=("term", "period"),
        ),
        Report(
            "class_lists",
            "students",
            "Class lists",
            "Printable registers with guardian phones",
            "students",
            class_lists,
            formats=("pdf", "csv"),
            params=("term", "class"),
        ),
        Report(
            "class_performance",
            "academics",
            "Class performance",
            "Averages and positions per subject",
            "exams",
            class_performance,
            params=("term", "class"),
        ),
        Report(
            "subject_analysis",
            "academics",
            "Subject analysis",
            "Grade distribution by teacher",
            "exams",
            subject_analysis,
        ),
        Report(
            "broadsheet",
            "academics",
            "Broadsheet",
            "All scores for a class on one sheet",
            "exams",
            broadsheet,
            params=("term", "class"),
            needs_class=True,
        ),
        Report(
            "attendance_summary",
            "attendance",
            "Attendance summary",
            "By class and student, this term",
            "attendance",
            attendance_summary,
            params=("term", "class"),
        ),
        Report(
            "chronic_absence",
            "attendance",
            "Chronic absence",
            "Students below the follow-up line",
            "attendance",
            chronic_absence,
        ),
        Report(
            "fee_collection",
            "finance",
            "Fee collection",
            "Daily, by method and by class",
            "fees",
            fee_collection,
        ),
        Report(
            "defaulters", "finance", "Defaulters", "Balances after the due date", "fees", defaulters
        ),
        Report(
            "cash_book",
            "finance",
            "Cash book",
            "All payments with receipt numbers",
            "fees",
            cash_book,
        ),
    )
}

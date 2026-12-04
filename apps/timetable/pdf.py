"""Printable timetables (G2): a class's or a teacher's week on an A4 landscape page, in the
report cards' Kente style; "all classes" or "all teachers" puts one week on each page.

Rows are the school day's periods; breaks and lunch run across the week as one band. Each
lesson shows the subject, and the teacher (a class's week) or the class (a teacher's
week), with the room when it isn't the class's own.
"""

import io
from dataclasses import dataclass, field

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from apps.exams.services.pdf import LINE, MUTED, Kente, _styles, _text

from . import rules

PAGE = landscape(A4)
WIDTH = PAGE[0] - 20 * mm
SOFT = colors.HexColor("#F6F1E4")


@dataclass
class Week:
    title: str  # "JHS 1A" or "Mr Kojo Asare"
    subtitle: str  # "Class teacher: …" or "24 lessons a week"
    lessons: list = field(default_factory=list)  # timetable.Lesson rows
    show: str = "teacher"  # what each cell names besides the subject: "teacher" or "class"


def _cell(lesson, show: str, styles) -> Paragraph:
    subject = lesson.assignment.subject.name
    other = ""
    if show == "teacher" and lesson.assignment.teacher:
        teacher = lesson.assignment.teacher
        other = f"{teacher.title + ' ' if teacher.title else ''}{teacher.last_name}".strip()
    elif show == "class":
        other = lesson.timetable.school_class.name
    lines = [f"<b>{_text(subject)}</b>"]
    if other:
        lines.append(_text(other))
    if lesson.room:
        lines.append(f'<font color="#6B675D">{_text(lesson.room)}</font>')
    return Paragraph("<br/>".join(lines), styles["cell"])


def _table(week: Week, days: list[int], periods: list, styles) -> Table:
    head = [Paragraph("", styles["head"])] + [
        Paragraph(_text(rules.DAY_NAMES[d]), styles["head"]) for d in days
    ]
    by_slot = {(lesson.day, lesson.period_id): lesson for lesson in week.lessons}
    data, commands = [head], []
    for row, period in enumerate(periods, start=1):
        times = f"{period.starts_at:%H:%M}–{period.ends_at:%H:%M}"
        label = Paragraph(
            f"<b>{_text(period.label or '')}</b><br/>{times}" if period.label else times,
            styles["time"],
        )
        if period.kind != rules.LESSON:
            name = period.label or rules.PERIOD_KINDS.get(period.kind, "")
            data.append([label, Paragraph(_text(name), styles["band"])] + [""] * (len(days) - 1))
            commands += [
                ("SPAN", (1, row), (-1, row)),
                ("BACKGROUND", (1, row), (-1, row), SOFT),
            ]
            continue
        cells = []
        for day in days:
            lesson = by_slot.get((day, period.pk))
            cells.append(_cell(lesson, week.show, styles) if lesson else "")
        data.append([label, *cells])
    first = 24 * mm
    table = Table(
        data,
        colWidths=[first] + [(WIDTH - first) / max(1, len(days))] * len(days),
        repeatRows=1,
    )
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), styles["primary"]),
                ("GRID", (0, 0), (-1, -1), 0.4, LINE),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 1), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 1), (-1, -1), 4),
                *commands,
            ]
        )
    )
    return table


def render(weeks: list[Week], *, school_name: str, primary: str, term_label: str) -> bytes:
    from .services import school_day

    day, periods = school_day()
    days = list(day.days)
    styles = _styles(primary)
    styles["cell"] = ParagraphStyle("cell", parent=styles["base"], fontSize=8.5, leading=10.5)
    styles["time"] = ParagraphStyle(
        "time", parent=styles["base"], fontSize=7.5, leading=9.5, textColor=MUTED
    )
    styles["band"] = ParagraphStyle(
        "band", parent=styles["base"], fontSize=8, textColor=MUTED, alignment=1
    )
    story = []
    for index, week in enumerate(weeks):
        if index:
            story.append(PageBreak())
        story += [
            Kente(WIDTH),
            Spacer(1, 3 * mm),
            Paragraph(_text(school_name), styles["school"]),
            Paragraph(_text(f"Timetable · {week.title} · {term_label}"), styles["title"]),
            Paragraph(_text(week.subtitle), styles["small"]),
            Spacer(1, 3 * mm),
            _table(week, days, periods, styles),
        ]
    if not weeks:
        story.append(Paragraph(_text("No published timetables to print."), styles["base"]))
    buffer = io.BytesIO()
    SimpleDocTemplate(
        buffer,
        pagesize=PAGE,
        leftMargin=10 * mm,
        rightMargin=10 * mm,
        topMargin=8 * mm,
        bottomMargin=8 * mm,
        title="Timetable",
    ).build(story)
    return buffer.getvalue()

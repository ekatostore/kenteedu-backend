"""Printable class lists: one class per A4 page, in the report cards' Kente style, with
empty Mon–Fri columns so a list doubles as a paper register."""

import io

from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from apps.exams.services.pdf import LINE, Kente, _styles, _text

WIDTH = A4[0] - 24 * mm
DAYS = ["M", "T", "W", "T", "F"]


def _school() -> dict:
    from apps.school.models import SchoolProfile

    profile = SchoolProfile.objects.filter(pk=1).first()
    return {
        "name": profile.name if profile else "",
        "primary_colour": (profile.primary_colour if profile else "") or "#123B2A",
    }


def class_lists_pdf(ctx, classes: list[tuple]) -> bytes:
    school = _school()
    styles = _styles(school["primary_colour"])
    story = []
    for index, (school_class, rows) in enumerate(classes):
        if index:
            story.append(PageBreak())
        teacher = school_class.class_teacher.user.full_name if school_class.class_teacher else ""
        story += [
            Kente(WIDTH),
            Spacer(1, 4 * mm),
            Paragraph(_text(school["name"]), styles["school"]),
            Paragraph(
                _text(f"Class list · {school_class.name} · {ctx.term.year.name}, {ctx.term.name}"),
                styles["title"],
            ),
            Paragraph(
                _text(f"Class teacher: {teacher or '—'} · {len(rows)} students"), styles["small"]
            ),
            Spacer(1, 4 * mm),
        ]
        head = ["No.", "Student", "Adm. no.", "Gender", "Guardian", "Phone", *DAYS]
        data = [[Paragraph(_text(h), styles["head"]) for h in head]]
        for row in rows:
            data.append([Paragraph(_text(str(v)), styles["base"]) for v in row] + [""] * 5)
        widths = [10 * mm, 40 * mm, 28 * mm, 17 * mm, 33 * mm, 25 * mm] + [6.6 * mm] * 5
        table = Table(data, colWidths=widths, repeatRows=1)
        table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), styles["primary"]),
                    ("LINEBELOW", (0, 1), (-1, -1), 0.4, LINE),
                    ("GRID", (6, 0), (-1, -1), 0.4, LINE),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ]
            )
        )
        story.append(table)
    if not classes:
        story.append(Paragraph(_text("No classes to list."), styles["base"]))
    buffer = io.BytesIO()
    SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=12 * mm,
        rightMargin=12 * mm,
        topMargin=10 * mm,
        bottomMargin=10 * mm,
        title="Class lists",
    ).build(story)
    return buffer.getvalue()

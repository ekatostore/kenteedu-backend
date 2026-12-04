"""Report card PDFs (Print / Download PDF on screen 06/08), drawn with reportlab: A4, one card
per page, laid out like the design (kente band, school header, details, subjects table,
remarks, signatures, grading key)."""

import io
import logging

from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.platypus import (
    Flowable,
    Image,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

logger = logging.getLogger(__name__)

KENTE = ["#E3A72F", "#E3A72F", "#1F6B45", "#E3A72F", "#B53A2E", "#1E1D19"]
INK = colors.HexColor("#1E1D19")
MUTED = colors.HexColor("#5C5747")
LINE = colors.HexColor("#ECE2C8")
WIDTH = A4[0] - 36 * mm


def _styles(primary: str) -> dict:
    base = ParagraphStyle("base", fontName="Helvetica", fontSize=9, leading=12, textColor=INK)
    return {
        "base": base,
        "school": ParagraphStyle(
            "school", parent=base, fontName="Helvetica-Bold", fontSize=17, leading=20
        ),
        "small": ParagraphStyle("small", parent=base, fontSize=8, leading=10, textColor=MUTED),
        "italic": ParagraphStyle(
            "italic", parent=base, fontName="Helvetica-Oblique", fontSize=8, textColor=MUTED
        ),
        "title": ParagraphStyle(
            "title",
            parent=base,
            fontName="Helvetica-Bold",
            fontSize=13,
            leading=16,
            alignment=TA_RIGHT,
        ),
        "right": ParagraphStyle("right", parent=base, textColor=MUTED, alignment=TA_RIGHT),
        "label": ParagraphStyle("label", parent=base, fontSize=7, leading=9, textColor=MUTED),
        "value": ParagraphStyle("value", parent=base, fontName="Helvetica-Bold"),
        "head": ParagraphStyle(
            "head", parent=base, fontName="Helvetica-Bold", textColor=colors.white
        ),
        "primary": colors.HexColor(primary),
    }


class Kente(Flowable):
    """The striped band across the top of the card."""

    def __init__(self, width: float, height: float = 3 * mm):
        super().__init__()
        self.width, self.height = width, height

    def draw(self):
        stripe = 4 * mm
        x, i = 0.0, 0
        while x < self.width:
            self.canv.setFillColor(colors.HexColor(KENTE[i % len(KENTE)]))
            self.canv.rect(x, 0, min(stripe, self.width - x), self.height, stroke=0, fill=1)
            x += stripe
            i += 1


def _text(value) -> str:
    from xml.sax.saxutils import escape

    return escape("" if value is None else str(value))


def _number(value) -> str:
    if value is None:
        return "—"
    return f"{value:g}" if isinstance(value, float) else str(value)


def _logo(styles: dict, name: str):
    from apps.school.models import SchoolLogo

    logo = SchoolLogo.objects.filter(pk=1).first()
    if logo is not None and logo.content_type == "image/png":
        try:
            return Image(
                ImageReader(io.BytesIO(bytes(logo.content))), width=18 * mm, height=18 * mm
            )
        except Exception:  # a broken image mustn't stop the report card
            logger.warning("School logo couldn't be drawn on a report card", exc_info=True)
    initial = Table([[name[:1].upper() or "S"]], colWidths=[18 * mm], rowHeights=[18 * mm])
    initial.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), styles["primary"]),
                ("TEXTCOLOR", (0, 0), (-1, -1), colors.HexColor("#E3A72F")),
                ("FONTNAME", (0, 0), (-1, -1), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 22),
                ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ]
        )
    )
    return initial


def _card(data: dict, styles: dict) -> list:
    school, term, student = data["school"], data["term"], data["student"]
    record = data["card"]
    story = [Kente(WIDTH), Spacer(1, 6 * mm)]

    contact = " · ".join(p for p in (school["address"], school["phone"]) if p)
    header = Table(
        [
            [
                _logo(styles, school["name"]),
                [
                    Paragraph(_text(school["name"]), styles["school"]),
                    Paragraph(_text(contact), styles["small"]),
                    Paragraph(_text(school["motto"]), styles["italic"]),
                ],
                [
                    Paragraph("Terminal Report", styles["title"]),
                    Paragraph(_text(f"{term['name']} · {term['year']}"), styles["right"]),
                ],
            ]
        ],
        colWidths=[22 * mm, WIDTH - 72 * mm, 50 * mm],
    )
    header.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LINEBELOW", (0, 0), (-1, 0), 1.2, INK),
                ("BOTTOMPADDING", (0, 0), (-1, 0), 8),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ]
        )
    )
    story += [header, Spacer(1, 4 * mm)]

    attendance = data["attendance"]["label"] if data["attendance"] else "—"
    next_term = f"{data['next_term_begins']:%d %b %Y}" if data["next_term_begins"] else "—"
    facts = [
        ("Name", student.full_name),
        ("Admission no.", student.admission_number),
        ("Class", data["school_class"].name),
        ("Position in class", data["position"] or "—"),
        ("Overall average", _number(data["average"])),
        ("Attendance", attendance),
        ("House", student.house or "—"),
        ("Next term begins", next_term),
        ("Promoted to", (record.promoted_to if record and record.promoted_to else "—")),
    ]
    cells = [
        [
            [
                Paragraph(_text(label.upper()), styles["label"]),
                Paragraph(_text(value), styles["value"]),
            ]
            for label, value in facts[i : i + 3]
        ]
        for i in range(0, len(facts), 3)
    ]
    grid = Table(cells, colWidths=[WIDTH / 3] * 3)
    grid.setStyle(
        TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)])
    )
    story += [grid, Spacer(1, 3 * mm)]

    weights = data["weights"]
    head = ["Subject", f"Class ({weights['class']})", f"Exam ({weights['exam']})", "Total", "Grade"]
    show_position = any(s["position"] for s in data["subjects"])
    if show_position:
        head.append("Position")
    head.append("Remark")
    rows = [[Paragraph(h, styles["head"]) for h in head]]
    for subject in data["subjects"]:
        row = [
            Paragraph(_text(subject["subject"].name), styles["base"]),
            _number(subject["class_part"]),
            _number(subject["exam_part"]),
            _number(subject["total"]),
            subject["grade"] or "—",
        ]
        if show_position:
            row.append(subject["position"] or "—")
        row.append(Paragraph(_text(subject["remark"]), styles["base"]))
        rows.append(row)
    if show_position:
        widths = [52 * mm, 20 * mm, 20 * mm, 15 * mm, 14 * mm, 18 * mm]
    else:
        widths = [60 * mm, 22 * mm, 22 * mm, 17 * mm, 16 * mm]
    widths.append(WIDTH - sum(widths))
    table = Table(rows, colWidths=widths, repeatRows=1)
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), styles["primary"]),
                ("GRID", (0, 0), (-1, -1), 0.5, LINE),
                ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
                ("FONTSIZE", (0, 1), (-1, -1), 9),
                ("FONTNAME", (3, 1), (3, -1), "Helvetica-Bold"),
                ("ALIGN", (1, 1), (-2, -1), "CENTER"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    story += [table, Spacer(1, 4 * mm)]

    def box(label, text, width):
        inner = Table(
            [
                [
                    [
                        Paragraph(_text(label.upper()), styles["label"]),
                        Paragraph(_text(text or "—"), styles["base"]),
                    ]
                ]
            ],
            colWidths=[width],
        )
        inner.setStyle(
            TableStyle(
                [
                    ("BOX", (0, 0), (-1, -1), 0.6, LINE),
                    ("TOPPADDING", (0, 0), (-1, -1), 5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ]
            )
        )
        return inner

    half = (WIDTH - 4 * mm) / 2
    pair = Table(
        [
            [
                box("Conduct & attitude", record.conduct if record else "", half),
                box("Interests", record.interests if record else "", half),
            ]
        ],
        colWidths=[half + 4 * mm, half],
    )
    pair.setStyle(
        TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (0, 0), 4 * mm)])
    )
    story += [
        pair,
        Spacer(1, 3 * mm),
        box("Class teacher’s remark", record.class_teacher_remark if record else "", WIDTH),
    ]
    if record and record.head_remark:
        story += [
            Spacer(1, 3 * mm),
            box(f"{data['signatures']['head_title']}’s remark", record.head_remark, WIDTH),
        ]

    signatures = data["signatures"]
    signs = Table(
        [
            [
                Paragraph(
                    _text(f"Class teacher · {signatures['class_teacher']}".rstrip(" ·")),
                    styles["small"],
                ),
                Paragraph(
                    _text(f"{signatures['head_title']} · {signatures['head_name']}".rstrip(" ·")),
                    styles["small"],
                ),
            ]
        ],
        colWidths=[half + 4 * mm, half],
    )
    signs.setStyle(
        TableStyle(
            [
                ("LINEABOVE", (0, 0), (0, 0), 0.8, INK),
                ("LINEABOVE", (1, 0), (1, 0), 0.8, INK),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (0, 0), 4 * mm),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    story += [Spacer(1, 14 * mm), signs, Spacer(1, 4 * mm)]
    key = " · ".join(
        f"{b['grade']} ({b['low']}–{b['high']}) {b['interpretation']}".strip()
        for b in data["grading_key"]
    )
    story.append(Paragraph(_text(f"Grading: {key}"), styles["small"]))
    if school["footer"]:
        story.append(Paragraph(_text(school["footer"]), styles["small"]))
    if data["status"] != "published":
        story.append(Paragraph("Draft — not yet published", styles["italic"]))
    return story


def render(cards: list[dict]) -> bytes:
    """One PDF with a card per page."""
    buffer = io.BytesIO()
    first = cards[0]["school"] if cards else {"primary_colour": "#123B2A", "name": ""}
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=14 * mm,
        bottomMargin=14 * mm,
        title=f"Report cards · {first['name']}",
        author=first["name"],
    )
    styles = _styles(first["primary_colour"])
    story = []
    for index, data in enumerate(cards):
        if index:
            story.append(PageBreak())
        story += _card(data, styles)
    doc.build(story)
    return buffer.getvalue()

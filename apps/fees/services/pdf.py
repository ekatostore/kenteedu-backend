"""Receipt and invoice PDFs, in the report cards' Kente style."""

import io

from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A5
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from apps.core.ghana import format_ghana_phone
from apps.exams.services.pdf import LINE, Kente, _logo, _styles, _text

from .. import rules
from ..models import Invoice, Payment

WIDTH = A5[0] - 24 * mm


def _school() -> dict:
    from apps.school.models import SchoolProfile

    profile = SchoolProfile.objects.filter(pk=1).first()
    if profile is None:
        return {"name": "", "address": "", "phone": "", "primary_colour": "#123B2A"}
    return {
        "name": profile.name,
        "address": ", ".join(p for p in (profile.street_address, profile.city) if p),
        "phone": format_ghana_phone(profile.phone) if profile.phone else "",
        "primary_colour": profile.primary_colour or "#123B2A",
    }


def _header(school: dict, styles: dict, title: str, number: str) -> list:
    contact = " · ".join(p for p in (school["address"], school["phone"]) if p)
    head = Table(
        [
            [
                _logo(styles, school["name"]),
                [
                    Paragraph(_text(school["name"]), styles["school"]),
                    Paragraph(_text(contact), styles["small"]),
                ],
                [
                    Paragraph(_text(title), styles["title"]),
                    Paragraph(_text(number), styles["right"]),
                ],
            ]
        ],
        colWidths=[20 * mm, WIDTH - 62 * mm, 42 * mm],
    )
    head.setStyle(
        TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 0)])
    )
    return [Kente(WIDTH), Spacer(1, 4 * mm), head, Spacer(1, 4 * mm)]


def _facts(pairs: list[tuple[str, str]], styles: dict) -> Table:
    cells = [
        [Paragraph(_text(label), styles["label"]), Paragraph(_text(value), styles["value"])]
        for label, value in pairs
    ]
    table = Table(cells, colWidths=[32 * mm, WIDTH - 32 * mm])
    table.setStyle(
        TableStyle(
            [
                ("LINEBELOW", (0, 0), (-1, -1), 0.4, LINE),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ]
        )
    )
    return table


def _lines(rows: list[tuple[str, str]], styles: dict, *, bold_last: int = 1) -> Table:
    head_right = ParagraphStyle("head_right", parent=styles["head"], alignment=TA_RIGHT)
    data = [[Paragraph("Item", styles["head"]), Paragraph("Amount", head_right)]]
    data += [
        [Paragraph(_text(a), styles["base"]), Paragraph(_text(b), styles["right"])] for a, b in rows
    ]
    table = Table(data, colWidths=[WIDTH - 36 * mm, 36 * mm])
    style = [
        ("BACKGROUND", (0, 0), (-1, 0), styles["primary"]),
        ("LINEBELOW", (0, 1), (-1, -1), 0.4, LINE),
        ("ALIGN", (1, 0), (1, -1), "RIGHT"),
    ]
    for index in range(len(data) - bold_last, len(data)):
        style.append(("FONTNAME", (0, index), (-1, index), "Helvetica-Bold"))
    table.setStyle(TableStyle(style))
    return table


def _build(story: list, title: str) -> bytes:
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A5,
        leftMargin=12 * mm,
        rightMargin=12 * mm,
        topMargin=10 * mm,
        bottomMargin=10 * mm,
        title=title,
    )
    doc.build(story)
    return buffer.getvalue()


def receipt(payment: Payment) -> bytes:
    school = _school()
    styles = _styles(school["primary_colour"])
    invoice, student = payment.invoice, payment.student
    method = rules.METHODS.get(payment.method, payment.method)
    if payment.network:
        method += f" ({rules.NETWORKS.get(payment.network, payment.network)})"
    story = _header(school, styles, "Payment receipt", payment.receipt_number)
    story.append(
        _facts(
            [
                ("Received from", f"{student.full_name} ({student.admission_number})"),
                ("Class", invoice.class_name),
                ("Invoice", f"{invoice.number} · {invoice.term.name}"),
                ("Date", f"{payment.paid_on.day} {payment.paid_on:%B %Y}"),
                ("Method", method),
                ("Reference", payment.reference or "—"),
            ],
            styles,
        )
    )
    story += [
        Spacer(1, 5 * mm),
        _lines(
            [
                ("Amount paid", rules.ghs(payment.amount)),
                ("Invoice total", rules.ghs(invoice.total)),
                ("Paid to date", rules.ghs(invoice.paid)),
                ("Balance remaining", rules.ghs(invoice.balance)),
            ],
            styles,
            bold_last=1,
        ),
    ]
    if payment.state == Payment.State.REVERSED:
        story += [
            Spacer(1, 4 * mm),
            Paragraph(_text(f"REVERSED: {payment.reverse_reason}"), styles["italic"]),
        ]
    by = payment.received_by.get_full_name() if payment.received_by else ""
    story += [
        Spacer(1, 6 * mm),
        Paragraph(_text(f"Received by {by}. Thank you." if by else "Thank you."), styles["small"]),
    ]
    return _build(story, f"Receipt {payment.receipt_number}")


def invoice_pdf(invoice: Invoice) -> bytes:
    school = _school()
    styles = _styles(school["primary_colour"])
    student = invoice.student
    story = _header(school, styles, "Fee invoice", invoice.number)
    story.append(
        _facts(
            [
                ("Student", f"{student.full_name} ({student.admission_number})"),
                ("Class", invoice.class_name),
                ("Term", f"{invoice.term.name}, {invoice.term.year.name}"),
                ("Due", f"{invoice.due_on.day} {invoice.due_on:%B %Y}" if invoice.due_on else "—"),
            ],
            styles,
        )
    )
    rows = [(line.description, rules.ghs(line.amount)) for line in invoice.lines.all()]
    rows += [
        ("Total", rules.ghs(invoice.total)),
        ("Paid", rules.ghs(invoice.paid)),
        ("Balance", rules.ghs(invoice.balance)),
    ]
    story += [Spacer(1, 5 * mm), _lines(rows, styles, bold_last=3)]
    if invoice.state != Invoice.State.ISSUED:
        story += [
            Spacer(1, 4 * mm),
            Paragraph(_text(invoice.get_state_display().upper()), styles["italic"]),
        ]
    story.append(Spacer(1, 4 * mm))
    story.append(
        Paragraph(
            _text(
                "Pay at the school office, by bank or by Mobile Money. Quote the invoice number."
            ),
            styles["small"],
        )
    )
    return _build(story, f"Invoice {invoice.number}")

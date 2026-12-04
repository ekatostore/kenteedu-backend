"""Invoice PDFs ("Download PDF" on 02/14 and in a school's billing history), laid out like
the design: kente band, KenteEdu header, details, lines, totals, payments, how to pay.

Amounts use "GHS": the cedi sign isn't in the PDF's built-in fonts.
"""

import io

from django.conf import settings
from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from apps.exams.services.pdf import Kente

from . import rules
from .models import BillingPolicy, Invoice, Payment
from .services.reporting import held_for, status_of

INK = colors.HexColor("#1E1D19")
MUTED = colors.HexColor("#5C5747")
LINE = colors.HexColor("#ECE2C8")
GOLD = colors.HexColor("#E3A72F")
RED = colors.HexColor("#B53A2E")
GREEN = colors.HexColor("#1F6B45")
WIDTH = A4[0] - 36 * mm


def _styles() -> dict:
    base = ParagraphStyle("base", fontName="Helvetica", fontSize=9.5, leading=13, textColor=INK)
    return {
        "base": base,
        "brand": ParagraphStyle("brand", parent=base, fontSize=17, leading=20),
        "small": ParagraphStyle("small", parent=base, fontSize=8, leading=10.5, textColor=MUTED),
        "title": ParagraphStyle(
            "title",
            parent=base,
            fontName="Helvetica-Bold",
            fontSize=17,
            leading=21,
            alignment=TA_RIGHT,
        ),
        "status": ParagraphStyle(
            "status", parent=base, fontName="Helvetica-Bold", fontSize=9, alignment=TA_RIGHT
        ),
        "label": ParagraphStyle("label", parent=base, fontSize=8, leading=10, textColor=MUTED),
        "value": ParagraphStyle("value", parent=base, fontName="Helvetica-Bold"),
        "head": ParagraphStyle(
            "head", parent=base, fontName="Helvetica-Bold", fontSize=8, textColor=MUTED
        ),
        "head_r": ParagraphStyle(
            "head_r",
            parent=base,
            fontName="Helvetica-Bold",
            fontSize=8,
            textColor=MUTED,
            alignment=TA_RIGHT,
        ),
        "right": ParagraphStyle("right", parent=base, alignment=TA_RIGHT),
        "total": ParagraphStyle(
            "total",
            parent=base,
            fontName="Helvetica-Bold",
            fontSize=13,
            leading=17,
            alignment=TA_RIGHT,
        ),
        "total_l": ParagraphStyle(
            "total_l", parent=base, fontName="Helvetica-Bold", fontSize=11, leading=17
        ),
    }


def _t(value) -> str:
    from xml.sax.saxutils import escape

    return escape("" if value is None else str(value))


def _company() -> dict:
    from apps.console.models import PlatformSettings

    platform = PlatformSettings.load()
    policy = BillingPolicy.current()
    return {
        "name": platform.company_name or settings.PRODUCT_NAME,
        "address": policy.company_address,
        "tin": platform.company_tin,
        "phone": platform.support_phone,
        "email": platform.support_email,
        "bank": policy.bank_details,
    }


def _logo(name: str) -> Table:
    box = Table([[name[:1].upper() or "K"]], colWidths=[14 * mm], rowHeights=[14 * mm])
    box.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), GOLD),
                ("TEXTCOLOR", (0, 0), (-1, -1), INK),
                ("FONTNAME", (0, 0), (-1, -1), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 16),
                ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ]
        )
    )
    return box


def _detail(label: str, value: str, styles: dict) -> list:
    return [Paragraph(_t(label), styles["label"]), Paragraph(_t(value or "—"), styles["value"])]


def invoice_pdf(invoice: Invoice) -> bytes:
    styles = _styles()
    company = _company()
    today = timezone.localdate()
    state = status_of(invoice, today, held_for(invoice))
    status_colour = {"paid": GREEN, "void": MUTED}.get(
        state["status"], RED if state["status"].startswith("overdue") else MUTED
    )
    to = invoice.billed_to or {}
    buffer = io.BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=14 * mm,
        bottomMargin=16 * mm,
        title=f"Invoice {invoice.number}",
        author=company["name"],
    )
    contact = " · ".join(
        p for p in (company["address"], f"TIN {company['tin']}" if company["tin"] else "") if p
    )
    status_style = ParagraphStyle("st", parent=styles["status"], textColor=status_colour)
    head = Table(
        [
            [
                _logo(company["name"]),
                [
                    Paragraph(_t(company["name"]), styles["brand"]),
                    Paragraph(_t(contact), styles["small"]),
                ],
                [
                    Paragraph(_t(f"Invoice {invoice.number}"), styles["title"]),
                    Paragraph(_t(state["status_detail"]), status_style),
                ],
            ]
        ],
        colWidths=[18 * mm, WIDTH - 98 * mm, 80 * mm],
    )
    head.setStyle(
        TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (0, 0), 0)])
    )
    plan = invoice.plan.label if invoice.plan else "—"
    details = Table(
        [
            [
                _detail("Billed to", to.get("school") or invoice.school.name, styles),
                _detail("Tenant", to.get("tenant", ""), styles),
                _detail("Issued", rules.day_month_year(invoice.issued_on), styles),
            ],
            [
                _detail("Due", rules.day_month_year(invoice.due_on), styles),
                _detail("Plan", plan, styles),
                _detail("Period", invoice.period_label, styles),
            ],
        ],
        colWidths=[WIDTH / 3] * 3,
    )
    details.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
            ]
        )
    )

    rows = [
        [
            Paragraph("DESCRIPTION", styles["head"]),
            Paragraph("QTY", styles["head_r"]),
            Paragraph("UNIT PRICE", styles["head_r"]),
            Paragraph("AMOUNT", styles["head_r"]),
        ]
    ]
    for line in invoice.lines.all():
        rows.append(
            [
                Paragraph(_t(line.description), styles["base"]),
                Paragraph(f"{line.quantity:,}", styles["right"]),
                Paragraph(_t(rules.ghs(line.unit_price)), styles["right"]),
                Paragraph(_t(rules.ghs(line.amount)), styles["right"]),
            ]
        )
    lines = Table(rows, colWidths=[WIDTH - 88 * mm, 18 * mm, 34 * mm, 36 * mm], repeatRows=1)
    lines.setStyle(
        TableStyle(
            [
                ("LINEBELOW", (0, 0), (-1, -1), 0.6, LINE),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )

    payments = list(invoice.payments.filter(state=Payment.State.RECORDED).order_by("received_on"))
    totals_rows = [
        [
            Paragraph("Subtotal", styles["base"]),
            Paragraph(rules.ghs(invoice.subtotal), styles["right"]),
        ],
    ]
    if invoice.tax:
        totals_rows.append(
            [Paragraph("Tax", styles["base"]), Paragraph(rules.ghs(invoice.tax), styles["right"])]
        )
    if invoice.credit:
        totals_rows.append(
            [
                Paragraph("Credit", styles["base"]),
                Paragraph(f"- {rules.ghs(invoice.credit)}", styles["right"]),
            ]
        )
    totals_rows.append(
        [
            Paragraph("Paid", styles["base"]),
            Paragraph(rules.ghs(invoice.amount_paid), styles["right"]),
        ]
    )
    totals_rows.append(
        [
            Paragraph("Balance due", styles["total_l"]),
            Paragraph(rules.ghs(invoice.balance), styles["total"]),
        ]
    )
    totals = Table(totals_rows, colWidths=[40 * mm, 46 * mm], hAlign="RIGHT")
    totals.setStyle(
        TableStyle(
            [("LINEABOVE", (0, -1), (-1, -1), 0.8, LINE), ("TOPPADDING", (0, -1), (-1, -1), 6)]
        )
    )

    story = [
        Kente(WIDTH, 3 * mm),
        Spacer(1, 6 * mm),
        head,
        Spacer(1, 7 * mm),
        details,
        Spacer(1, 3 * mm),
        lines,
        Spacer(1, 5 * mm),
        totals,
    ]
    if payments:
        story += [Spacer(1, 6 * mm), Paragraph("PAYMENTS", styles["head"]), Spacer(1, 2 * mm)]
        for p in payments:
            how = rules.METHODS.get(p.method, p.method) + (
                f" · {p.reference}" if p.reference else ""
            )
            story.append(
                Paragraph(
                    _t(
                        f"{rules.day_month_year(p.received_on)} · {p.receipt_number} · {how} · "
                        f"{rules.ghs(p.amount)}"
                    ),
                    styles["base"],
                )
            )
    if invoice.state == Invoice.State.VOID:
        story += [
            Spacer(1, 6 * mm),
            Paragraph(_t(f"This invoice is void: {invoice.void_reason}"), styles["value"]),
        ]
    elif invoice.balance > 0:
        story += [
            Spacer(1, 8 * mm),
            Paragraph("HOW TO PAY", styles["head"]),
            Spacer(1, 2 * mm),
            Paragraph(
                "Pay online by Mobile Money or card in Settings > Subscription, "
                f"or by bank transfer quoting {invoice.number}.",
                styles["base"],
            ),
        ]
        if company["bank"]:
            for row in company["bank"].splitlines():
                if row.strip():
                    story.append(Paragraph(_t(row.strip()), styles["small"]))
    footer = " · ".join(p for p in (company["email"], company["phone"]) if p)
    if footer:
        story += [Spacer(1, 10 * mm), Paragraph(_t(f"Questions? {footer}"), styles["small"])]
    document.build(story)
    return buffer.getvalue()

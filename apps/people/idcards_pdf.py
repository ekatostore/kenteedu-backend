"""Drawing student ID cards (screen 05/12) with reportlab, from plain dicts (no database).

Front: the school's band (logo or initial, name, "STUDENT ID · 2026/27"), the Kente stripe,
an initials disc, name, admission number, class, guardian's phone, "Valid to", and a QR code
(signed, for gate check-in) or a barcode of the admission number. Back: who to return it to.
"""

import io
import logging

from reportlab.graphics import renderPDF
from reportlab.graphics.barcode import code128, qr
from reportlab.graphics.shapes import Drawing
from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from . import idcard_rules as layout_rules

logger = logging.getLogger(__name__)
KENTE = ["#E3A72F", "#E3A72F", "#1F6B45", "#E3A72F", "#B53A2E", "#1E1D19"]
GOLD = colors.HexColor("#E3A72F")
INK = colors.HexColor("#1E1D19")
MUTED = colors.HexColor("#5C5747")
DISCS = [
    ("#FBE3A6", "#7A5306"),
    ("#D3EBDD", "#1F6B45"),
    ("#F4D2CF", "#8E2A21"),
    ("#DCE3F1", "#2B3F6B"),
]
W, H = layout_rules.CARD_W * mm, layout_rules.CARD_H * mm
BAND = 15 * mm


def _fit(c: canvas.Canvas, text: str, font: str, size: float, width: float) -> float:
    """The largest font size up to size at which text fits width."""
    while size > 5 and c.stringWidth(text, font, size) > width:
        size -= 0.5
    return size


def _band(c: canvas.Canvas, school: dict, subtitle: str) -> None:
    primary = colors.HexColor(school.get("primary_colour") or "#123B2A")
    c.setFillColor(primary)
    c.roundRect(0, H - BAND, W, BAND, 3 * mm, stroke=0, fill=1)
    c.rect(0, H - BAND, W, 4 * mm, stroke=0, fill=1)  # square off the band's lower corners
    stripe, x, i = 3 * mm, 0.0, 0
    while x < W:
        c.setFillColor(colors.HexColor(KENTE[i % len(KENTE)]))
        c.rect(x, H - BAND - 1.2 * mm, min(stripe, W - x), 1.2 * mm, stroke=0, fill=1)
        x, i = x + stripe, i + 1
    logo = school.get("logo")
    box = 9 * mm
    drawn = False
    if logo:
        try:
            c.drawImage(
                ImageReader(io.BytesIO(logo)),
                3.5 * mm,
                H - BAND + 3 * mm,
                box,
                box,
                mask="auto",
                preserveAspectRatio=True,
            )
            drawn = True
        except Exception:  # a broken logo mustn't stop the cards
            logger.warning("School logo couldn't be drawn on an ID card", exc_info=True)
    if not drawn:
        c.setFillColor(GOLD)
        c.roundRect(3.5 * mm, H - BAND + 3 * mm, box, box, 1.5 * mm, stroke=0, fill=1)
        c.setFillColor(primary)
        c.setFont("Helvetica-Bold", 14)
        c.drawCentredString(
            3.5 * mm + box / 2, H - BAND + 5.6 * mm, (school["name"][:1] or "S").upper()
        )
    c.setFillColor(colors.white)
    size = _fit(c, school["name"], "Helvetica-Bold", 10.5, W - 18 * mm)
    c.setFont("Helvetica-Bold", size)
    c.drawString(15 * mm, H - 7.5 * mm, school["name"])
    c.setFillColor(GOLD)
    c.setFont("Helvetica", 5.5)
    c.drawString(15 * mm, H - 11 * mm, subtitle.upper())


def _photo(c: canvas.Canvas, photo: bytes | None) -> bool:
    """The student's photo in the disc (clipped to a circle). False: none, or unreadable."""
    if not photo:
        return False
    try:
        c.saveState()
        clip = c.beginPath()
        clip.circle(12 * mm, 18 * mm, 8.5 * mm)
        c.clipPath(clip, stroke=0, fill=0)
        c.drawImage(
            ImageReader(io.BytesIO(photo)), 3.5 * mm, 9.5 * mm, 17 * mm, 17 * mm, mask="auto"
        )
        c.restoreState()
        return True
    except Exception:  # a broken photo mustn't stop the cards: the initials show instead
        c.restoreState()
        logger.warning("A student photo couldn't be drawn on an ID card", exc_info=True)
        return False


def _front(c: canvas.Canvas, card: dict, school: dict, *, use_qr: bool, index: int) -> None:
    c.setFillColor(colors.white)
    c.setStrokeColor(colors.HexColor("#E2D7BC"))
    c.roundRect(0, 0, W, H, 3 * mm, stroke=1, fill=1)
    _band(c, school, f"Student ID · {school['year']}")
    disc, ink = DISCS[index % len(DISCS)]
    c.setFillColor(colors.HexColor(disc))
    c.circle(12 * mm, 18 * mm, 8.5 * mm, stroke=0, fill=1)
    if not _photo(c, card.get("photo")):
        c.setFillColor(colors.HexColor(ink))
        c.setFont("Helvetica-Bold", 13)
        c.drawCentredString(12 * mm, 16.3 * mm, card["initials"])
    left, text_w = 24 * mm, W - 24 * mm - 23 * mm
    c.setFillColor(INK)
    name = card["name"]
    if c.stringWidth(name, "Helvetica-Bold", 7) > text_w:  # too long to read: first + last
        name = card.get("short_name") or name
    size = _fit(c, name, "Helvetica-Bold", 9.5, text_w)
    c.setFont("Helvetica-Bold", size)
    c.drawString(left, 30 * mm, name)
    c.setFillColor(MUTED)
    c.setFont("Helvetica", 6.5)
    c.drawString(left, 26.3 * mm, card["admission_number"])
    rows = [
        ("Class", card["class_name"]),
        ("Guardian", card.get("guardian_phone") or "—"),
        ("Valid to", card["valid_to"]),
    ]
    y = 22.3 * mm
    for label, value in rows:
        c.setFillColor(INK)
        c.setFont("Helvetica", 6.5)
        c.drawString(left, y, f"{label}: ")
        c.setFont("Helvetica-Bold", 6.5)
        c.drawString(left + c.stringWidth(f"{label}: ", "Helvetica", 6.5), y, value)
        y -= 3.7 * mm
    if use_qr and card.get("token"):
        widget = qr.QrCodeWidget(card["token"], barLevel="M")
        x0, y0, x1, y1 = widget.getBounds()
        side = 19 * mm
        drawing = Drawing(side, side, transform=[side / (x1 - x0), 0, 0, side / (y1 - y0), 0, 0])
        drawing.add(widget)
        renderPDF.draw(drawing, c, W - side - 3 * mm, 6 * mm)
    else:
        barcode = code128.Code128(
            card["admission_number"], barHeight=14 * mm, barWidth=0.22 * mm, humanReadable=False
        )
        x = W - barcode.width - 3 * mm
        barcode.drawOn(c, max(x, W - 24 * mm), 9 * mm)


def _back(c: canvas.Canvas, school: dict) -> None:
    c.setFillColor(colors.white)
    c.setStrokeColor(colors.HexColor("#E2D7BC"))
    c.roundRect(0, 0, W, H, 3 * mm, stroke=1, fill=1)
    _band(c, school, f"Student ID · {school['year']}")
    c.setFillColor(INK)
    c.setFont("Helvetica-Bold", 7)
    c.drawString(5 * mm, 31 * mm, "If found, please return to:")
    c.setFont("Helvetica", 6.5)
    y = 27.5 * mm
    for line in (school["name"], school.get("address") or "", school.get("phone") or ""):
        if line:
            c.drawString(5 * mm, y, line[:70])
            y -= 3.5 * mm
    c.setFillColor(MUTED)
    c.setFont("Helvetica", 5.5)
    c.drawString(
        5 * mm,
        9 * mm,
        f"This card belongs to {school['name']}. Valid for {school['year']} only."[:95],
    )
    c.setStrokeColor(MUTED)
    c.line(W - 32 * mm, 14 * mm, W - 5 * mm, 14 * mm)
    c.drawRightString(W - 5 * mm, 10.5 * mm, "Head teacher")


def render(
    cards: list[dict], school: dict, *, layout: str = "a4", side: str = "front", use_qr: bool = True
) -> bytes:
    """A PDF of the cards. side "both" puts each sheet of fronts before its backs, mirrored,
    for duplex printing (flip on the long edge)."""
    page = layout_rules.page(layout)
    buffer = io.BytesIO()
    c = canvas.Canvas(buffer, pagesize=(page.width * mm, page.height * mm))
    c.setTitle(f"Student ID cards · {school['name']}")
    for chunk_index, chunk in enumerate(layout_rules.chunks(cards, page.per_page)):
        faces = {"front": ["front"], "back": ["back"], "both": ["front", "back"]}[side]
        for face in faces:
            spots = layout_rules.positions(layout, back=face == "back")
            for i, card in enumerate(chunk):
                x, y = spots[i]
                c.saveState()
                c.translate(x * mm, y * mm)
                if face == "front":
                    _front(c, card, school, use_qr=use_qr, index=chunk_index * page.per_page + i)
                else:
                    _back(c, school)
                c.restoreState()
            c.showPage()
    c.save()
    return buffer.getvalue()

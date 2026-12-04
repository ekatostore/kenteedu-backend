"""Student ID cards (screen 05/12): layout and the signed QR code. Pure Python.

Cards are CR80 (85.6 × 54 mm, bank-card size). Layouts:
- "a4": 8 cards per A4 sheet (2 × 4), with cutting room between them;
- "card": one card per page, for a card printer.

The QR code holds a signed token for gate check-in: the school, admission number and year,
with an HMAC so a photocopied or typed-up code can be told apart from a real one.
"""

import base64
import hashlib
import hmac
from dataclasses import dataclass
from datetime import date

CARD_W, CARD_H = 85.6, 54.0  # mm
A4_W, A4_H = 210.0, 297.0
GAP = 6.0
LAYOUTS = {"a4": "8 per A4 sheet", "card": "1 per page (card printer)"}
SIDES = {"front": "Front", "back": "Back", "both": "Front and back"}
TOKEN_PREFIX = "KE1"  # noqa: S105 (a format marker, not a secret)


@dataclass(frozen=True)
class Page:
    width: float
    height: float
    columns: int
    rows: int

    @property
    def per_page(self) -> int:
        return self.columns * self.rows


def page(layout: str) -> Page:
    if layout == "card":
        return Page(CARD_W, CARD_H, 1, 1)
    return Page(A4_W, A4_H, 2, 4)


def positions(layout: str, *, back: bool = False) -> list[tuple[float, float]]:
    """Each card's bottom-left corner in mm, in reading order (left to right, top to bottom).
    Backs are mirrored left-right, so after a long-edge duplex flip each back lands behind its
    own front."""
    p = page(layout)
    if layout == "card":
        return [(0.0, 0.0)]
    used_w = p.columns * CARD_W + (p.columns - 1) * GAP
    used_h = p.rows * CARD_H + (p.rows - 1) * GAP
    left = (p.width - used_w) / 2
    top = (p.height + used_h) / 2
    spots = []
    for row in range(p.rows):
        for column in range(p.columns):
            col = p.columns - 1 - column if back else column
            x = left + col * (CARD_W + GAP)
            y = top - (row + 1) * CARD_H - row * GAP
            spots.append((round(x, 2), round(y, 2)))
    return spots


def chunks(items: list, size: int) -> list[list]:
    return [items[i : i + size] for i in range(0, len(items), size)] or [[]]


def _signature(secret: str, body: str) -> str:
    digest = hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest()
    return base64.b32encode(digest[:10]).decode().rstrip("=")


def card_token(secret: str, *, school: str, admission_number: str, year: str) -> str:
    body = f"{TOKEN_PREFIX}:{school}:{admission_number}:{year}"
    return f"{body}:{_signature(secret, body)}"


def read_token(secret: str, token: str) -> dict | None:
    """{school, admission_number, year} if the token is genuine, else None."""
    parts = token.strip().split(":")
    if len(parts) != 5 or parts[0] != TOKEN_PREFIX:
        return None
    body = ":".join(parts[:4])
    if not hmac.compare_digest(parts[4], _signature(secret, body)):
        return None
    return {"school": parts[1], "admission_number": parts[2], "year": parts[3]}


def valid_to(year_ends_on: date) -> str:
    return f"{year_ends_on:%b %Y}"


def initials(first: str, last: str) -> str:
    return ((first[:1] or "") + (last[:1] or "")).upper() or "?"

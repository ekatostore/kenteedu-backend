"""SMS length rules. Pure Python; mirrors the frontend's src/lib/sms.ts.

Messages in the GSM 03.38 basic character set fit 160 characters in one SMS (153 per part
when split). Any other character — a curly apostrophe ’, the cedi sign ₵, ɛ or ɔ — switches
the whole message to UCS-2: 70 characters (67 per part), which costs more. to_gsm() swaps the
common offenders for plain equivalents before sending; anything else is left alone (a
person's name is never altered beyond that), so such a message is simply sent as UCS-2.
"""

import re
from dataclasses import dataclass

_GSM_BASIC = (
    "@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?"
    "¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà"
)
# Extension table: allowed, but each takes two characters.
_GSM_EXTENDED = "^{}\\[~]|€\f"

_BASIC = frozenset(_GSM_BASIC)
_EXTENDED = frozenset(_GSM_EXTENDED)

_REPLACEMENTS = {
    "‘": "'",
    "’": "'",
    "‚": "'",
    "“": '"',
    "”": '"',
    "„": '"',
    "–": "-",
    "—": "-",
    "…": "...",
    " ": " ",
    "₵": "GHS ",
    "ɛ": "e",
    "Ɛ": "E",
    "ɔ": "o",
    "Ɔ": "O",
    "•": "*",
}


@dataclass(frozen=True)
class SmsLength:
    encoding: str  # "GSM-7" or "UCS-2"
    characters: int
    parts: int


def sms_length(text: str) -> SmsLength:
    if all(char in _BASIC or char in _EXTENDED for char in text):
        characters = sum(2 if char in _EXTENDED else 1 for char in text)
        parts = 1 if characters <= 160 else -(-characters // 153)
        return SmsLength("GSM-7", characters, parts)
    characters = sum(2 if ord(char) > 0xFFFF else 1 for char in text)
    parts = 1 if characters <= 70 else -(-characters // 67)
    return SmsLength("UCS-2", characters, parts)


def to_gsm(text: str) -> str:
    """Swap typographic characters (’ “ – … ₵ ɛ ɔ) for plain ones that keep the SMS in GSM-7."""
    replaced = "".join(_REPLACEMENTS.get(char, char) for char in text)
    return re.sub(r" {2,}", " ", replaced)

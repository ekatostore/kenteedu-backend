import re
from dataclasses import dataclass

_GSM_BASIC = (
    "@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?"
    "¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà"
)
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
    encoding: str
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
    replaced = "".join(_REPLACEMENTS.get(char, char) for char in text)
    return re.sub(r" {2,}", " ", replaced)

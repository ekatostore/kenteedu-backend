import re
from dataclasses import dataclass

from .ghana import to_e164_ghana_phone

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@dataclass(frozen=True)
class Identifier:
    kind: str
    value: str


def parse_identifier(value: str | None) -> Identifier | None:
    text = (value or "").strip()
    if not text:
        return None
    if "@" in text:
        return Identifier("email", text.lower()) if _EMAIL.match(text) else None
    phone = to_e164_ghana_phone(text)
    return Identifier("phone", phone) if phone else None

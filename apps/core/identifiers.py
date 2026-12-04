""" "Email or phone number" fields (sign-in, password reset, invitations). Pure Python."""

import re
from dataclasses import dataclass

from .ghana import to_e164_ghana_phone

# Deliberately simple: the real check is whether a message reaches the address.
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@dataclass(frozen=True)
class Identifier:
    kind: str  # "email" or "phone"
    value: str  # lower-cased email, or E.164 phone


def parse_identifier(value: str | None) -> Identifier | None:
    """'A.Owusu@School.edu.gh' → email, '024 813 5520' → phone +233248135520, else None."""
    text = (value or "").strip()
    if not text:
        return None
    if "@" in text:
        return Identifier("email", text.lower()) if _EMAIL.match(text) else None
    phone = to_e164_ghana_phone(text)
    return Identifier("phone", phone) if phone else None

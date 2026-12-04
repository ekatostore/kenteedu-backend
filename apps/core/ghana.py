"""Ghana reference data and helpers. Mirrors the frontend's src/lib/ghana.ts — keep them in step.

Pure Python (no Django), so it is easy to test and reuse anywhere.
"""

import re
from datetime import date, timedelta

# The 16 regions of Ghana (since 2019). Values are sent as-is by the frontend.
REGIONS: tuple[str, ...] = (
    "Ahafo",
    "Ashanti",
    "Bono",
    "Bono East",
    "Central",
    "Eastern",
    "Greater Accra",
    "North East",
    "Northern",
    "Oti",
    "Savannah",
    "Upper East",
    "Upper West",
    "Volta",
    "Western",
    "Western North",
)

# Local numbers: 0 + 9 digits, where the first of those digits is 2–5 (mobile 02x/05x,
# fixed lines 03x). International: +233 or 233 instead of the 0.
_GHANA_PHONE = re.compile(r"^(?:\+?233|0)([2-5]\d{8})$")
_SEPARATORS = re.compile(r"[\s\-().]")


def _compact(value: str) -> str:
    return _SEPARATORS.sub("", value)


def is_ghana_phone(value: str) -> bool:
    return bool(_GHANA_PHONE.match(_compact(value)))


def to_e164_ghana_phone(value: str) -> str | None:
    """'024 813 5520' / '+233 24 813 5520' → '+233248135520'. None if not a Ghana number."""
    match = _GHANA_PHONE.match(_compact(value))
    return f"+233{match.group(1)}" if match else None


def format_ghana_phone(e164: str) -> str:
    """'+233248135520' → '024 813 5520' — how Ghanaians write numbers."""
    national = e164.removeprefix("+233")
    if not re.fullmatch(r"\d{9}", national):
        return e164
    return f"0{national[:2]} {national[2:5]} {national[5:]}"


def mask_ghana_phone(e164: str) -> str:
    """'+233248135520' → '024 ••• ••20', for messages that shouldn't show the full number."""
    formatted = format_ghana_phone(e164)
    if formatted == e164:
        return e164
    return f"{formatted[:3]} ••• ••{formatted[-2:]}"


def is_weekend(day: date) -> bool:
    return day.weekday() >= 5


def add_days(day: date, days: int) -> date:
    return day + timedelta(days=days)


def format_long_date(day: date) -> str:
    """date(2026, 12, 1) → 'Tuesday 1 December'.

    Built by hand because strftime's '%-d' (day without a leading zero) doesn't exist on
    Windows.
    """
    return f"{day:%A} {day.day} {day:%B}"


def format_short_date(day: date) -> str:
    """date(2026, 12, 1) → 'Tue 1 Dec'."""
    return f"{day:%a} {day.day} {day:%b}"

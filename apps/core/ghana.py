import re
from datetime import date, timedelta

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

_GHANA_PHONE = re.compile(r"^(?:\+?233|0)([2-5]\d{8})$")
_SEPARATORS = re.compile(r"[\s\-().]")


def _compact(value: str) -> str:
    return _SEPARATORS.sub("", value)


def is_ghana_phone(value: str) -> bool:
    return bool(_GHANA_PHONE.match(_compact(value)))


def to_e164_ghana_phone(value: str) -> str | None:
    match = _GHANA_PHONE.match(_compact(value))
    return f"+233{match.group(1)}" if match else None


def format_ghana_phone(e164: str) -> str:
    national = e164.removeprefix("+233")
    if not re.fullmatch(r"\d{9}", national):
        return e164
    return f"0{national[:2]} {national[2:5]} {national[5:]}"


def mask_ghana_phone(e164: str) -> str:
    formatted = format_ghana_phone(e164)
    if formatted == e164:
        return e164
    return f"{formatted[:3]} ••• ••{formatted[-2:]}"


def is_weekend(day: date) -> bool:
    return day.weekday() >= 5


def add_days(day: date, days: int) -> date:
    return day + timedelta(days=days)


def format_long_date(day: date) -> str:
    return f"{day:%A} {day.day} {day:%B}"


def format_short_date(day: date) -> str:
    return f"{day:%a} {day.day} {day:%b}"

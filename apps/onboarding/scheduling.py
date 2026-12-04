"""Rules for booking demos (screen 16). Pure Python."""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

DURATIONS = (30, 45, 60)
DAY_START = time(8, 0)
DAY_END = time(17, 0)
SLOT_MINUTES = 15
MAX_DAYS_AHEAD = 90


class SlotError(ValueError):
    def __init__(self, field: str, message: str):
        super().__init__(message)
        self.field = field


@dataclass(frozen=True)
class Slot:
    starts_at: datetime
    ends_at: datetime


def check_slot(
    *, day: date, start: time, duration_minutes: int, today: date, now_time: time | None = None
) -> None:
    """Raise SlotError(field, message) if the demo can't be booked at this time."""
    if duration_minutes not in DURATIONS:
        raise SlotError("duration_minutes", "Choose 30 minutes, 45 minutes or 1 hour.")
    if day < today:
        raise SlotError("date", "Choose today or a later date.")
    if day > today + timedelta(days=MAX_DAYS_AHEAD):
        raise SlotError("date", "Choose a date in the next 3 months.")
    if day.weekday() >= 5:
        raise SlotError("date", "Demos are on working days — choose Monday to Friday.")
    if start.minute % SLOT_MINUTES or start.second:
        raise SlotError("start_time", "Choose a time on the quarter hour, like 09:30.")
    end = (datetime.combine(day, start) + timedelta(minutes=duration_minutes)).time()
    if start < DAY_START or end > DAY_END or end <= start:
        raise SlotError("start_time", "Demos run between 08:00 and 17:00.")
    if day == today and now_time is not None and start <= now_time:
        raise SlotError("start_time", "That time has already passed today.")


def overlaps(a: Slot, b: Slot) -> bool:
    return a.starts_at < b.ends_at and b.starts_at < a.ends_at

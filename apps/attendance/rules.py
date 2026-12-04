"""Attendance rules with no database: which dates take a register, rates, and the report's
figures. Pure Python, tested directly (tests/test_rules.py).

How a rate is counted (shown on screen as "Average attendance"):
    rate = (present + late) / (present + late + absent)
Excused marks (an inter-school quiz, a hospital visit the school agreed to) are left out:
they neither help nor hurt. "Days lost" counts absences, halved when the school takes a
morning and an afternoon register.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta

PRESENT, ABSENT, LATE, EXCUSED = "present", "absent", "late", "excused"
STATUSES = {PRESENT: "Present", ABSENT: "Absent", LATE: "Late", EXCUSED: "Excused"}
LETTERS = {PRESENT: "P", ABSENT: "A", LATE: "L", EXCUSED: "E"}
SESSIONS = {"morning": "Morning", "afternoon": "Afternoon"}
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


@dataclass(frozen=True)
class TermDates:
    starts_on: date
    ends_on: date
    break_starts_on: date | None = None
    break_ends_on: date | None = None


def date_problem(
    day: date, *, today: date, term: TermDates | None, school_days: list[int]
) -> str | None:
    """Why a register can't be taken on this day (None = it can)."""
    if day > today:
        return "Registers can’t be taken for a future date."
    if term is None or not term.starts_on <= day <= term.ends_on:
        return "That day isn’t in a term."
    if term.break_starts_on and term.break_starts_on <= day <= term.break_ends_on:
        return "That day is in the mid-term break."
    if day.weekday() not in school_days:
        return f"{WEEKDAYS[day.weekday()]} isn’t a school day."
    return None


def school_days_in(term: TermDates, school_days: list[int], *, until: date) -> list[date]:
    """The dates that take a register, from the term's start to until (or the term's end),
    leaving out the mid-term break and days that aren't school days."""
    days = []
    day, last = term.starts_on, min(term.ends_on, until)
    while day <= last:
        on_break = bool(term.break_starts_on and term.break_starts_on <= day <= term.break_ends_on)
        if not on_break and day.weekday() in school_days:
            days.append(day)
        day += timedelta(days=1)
    return days


def can_change(submitted_on: date, today: date, *, window_days: int, whole_school: bool) -> bool:
    """A submitted register can be corrected for a few days; after that only by someone who
    sees the whole school (an admin)."""
    return whole_school or (today - submitted_on).days <= window_days


def rate(counts: dict) -> float | None:
    """Percentage (one decimal) or None when nothing counts yet."""
    attended = counts.get(PRESENT, 0) + counts.get(LATE, 0)
    possible = attended + counts.get(ABSENT, 0)
    return round(100 * attended / possible, 1) if possible else None


def days_lost(absent: int, registers_per_day: int) -> float:
    value = absent / max(registers_per_day, 1)
    return int(value) if value == int(value) else round(value, 1)


def week_of(term_start: date, day: date) -> int:
    """W1 is the week the term starts in (Monday-based), as on the header."""
    first_monday = term_start.toordinal() - term_start.weekday()
    return (day.toordinal() - day.weekday() - first_monday) // 7 + 1


def summarise(
    rows: list[tuple[date, str, int]], *, term_start: date, registers_per_day: int
) -> dict:
    """rows: (register date, status, count) for the submitted registers in view."""
    totals: Counter = Counter()
    weeks: dict[int, Counter] = defaultdict(Counter)
    weekdays: dict[int, Counter] = defaultdict(Counter)
    for day, status, count in rows:
        totals[status] += count
        weeks[week_of(term_start, day)][status] += count
        weekdays[day.weekday()][status] += count
    lates = {d: c[LATE] for d, c in weekdays.items() if c[LATE]}
    late_peak = max(lates, key=lambda d: (lates[d], -d)) if lates else None
    return {
        "counts": {s: totals[s] for s in STATUSES},
        "rate": rate(totals),
        "days_lost": days_lost(totals[ABSENT], registers_per_day),
        "late": totals[LATE],
        "late_peak_day": WEEKDAYS[late_peak] if late_peak is not None else None,
        "weekly": [{"week": w, "label": f"W{w}", "rate": rate(weeks[w])} for w in sorted(weeks)],
        "by_weekday": [
            {"day": d, "name": WEEKDAYS[d], "rate": rate(weekdays[d])} for d in sorted(weekdays)
        ],
    }

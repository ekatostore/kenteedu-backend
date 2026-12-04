"""Timetable rules with no database: the school day, clashes and auto-fill. Pure Python, so
they're tested directly (tests/test_rules.py)."""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import time
from itertools import pairwise

DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
LESSON = "lesson"
PERIOD_KINDS = {
    LESSON: "Lesson",
    "break": "Break",
    "lunch": "Lunch",
    "assembly": "Assembly",
    "other": "Other",
}


@dataclass(frozen=True)
class PeriodInput:
    starts_at: time
    ends_at: time
    kind: str = LESSON
    label: str = ""


# The day on screen 06/04: six lessons, a break and lunch.
DEFAULT_DAY = (
    PeriodInput(time(8, 0), time(8, 45)),
    PeriodInput(time(8, 45), time(9, 30)),
    PeriodInput(time(9, 30), time(9, 50), "break", "Break"),
    PeriodInput(time(9, 50), time(10, 35)),
    PeriodInput(time(10, 35), time(11, 20)),
    PeriodInput(time(11, 20), time(12, 0), "lunch", "Lunch"),
    PeriodInput(time(12, 0), time(12, 45)),
    PeriodInput(time(12, 45), time(13, 30)),
)
DEFAULT_DAYS = (0, 1, 2, 3, 4)  # Monday to Friday


def check_day(periods: list[PeriodInput], days: list[int]) -> list[str]:
    """Problems with a school day, as sentences ([] = fine)."""
    problems = []
    if not days:
        problems.append("Choose at least one school day.")
    if any(d not in range(7) for d in days) or len(set(days)) != len(days):
        problems.append("Each day can be chosen once.")
    if not periods:
        problems.append("Add at least one period.")
    if periods and not any(p.kind == LESSON for p in periods):
        problems.append("Add at least one lesson period.")
    for index, period in enumerate(periods, start=1):
        if period.kind not in PERIOD_KINDS:
            problems.append(f"Period {index} has an unknown type.")
        if period.ends_at <= period.starts_at:
            problems.append(f"Period {index} must end after it starts.")
    for before, after in pairwise(periods):
        if after.starts_at < before.ends_at:
            problems.append(
                f"{after.starts_at:%H:%M} starts before the period before it ends "
                f"({before.ends_at:%H:%M})."
            )
    return problems


# --- the week of one class ----------------------------------------------------------------------


@dataclass
class Need:
    """A subject a class takes: its assignment row, teacher and periods per week."""

    assignment: int
    subject: str
    teacher: int | None
    periods: int


@dataclass
class Week:
    """One class's week: the lesson slots, what's placed and what other classes hold.

    slots: (day, period) pairs that are lesson periods, in order.
    placed: (day, period) → assignment id.
    teacher_busy: (teacher, day, period) taken by other classes.
    """

    slots: list[tuple[int, int]]
    placed: dict[tuple[int, int], int] = field(default_factory=dict)
    teacher_busy: set[tuple[int, int, int]] = field(default_factory=set)


def unscheduled(needs: list[Need], placed: dict[tuple[int, int], int]) -> dict[int, int]:
    """assignment id → lessons still to place ("French · 1")."""
    counts = Counter(placed.values())
    return {
        n.assignment: n.periods - counts[n.assignment]
        for n in needs
        if n.periods - counts[n.assignment] > 0
    }


def auto_fill(needs: list[Need], week: Week, *, max_per_day: int = 2) -> dict:
    """Place the unscheduled lessons into free slots without teacher clashes.

    Greedy and deterministic: the subjects with most lessons left go first; each lesson goes
    on the day with fewest of that subject so far (spreading them through the week), at the
    earliest free period that day. A subject gets at most max_per_day lessons a day unless
    there's no other way. Returns {"placed": [(day, period, assignment)], "left": {id: n}}.
    """
    by_id = {n.assignment: n for n in needs}
    taken = dict(week.placed)
    busy = set(week.teacher_busy)
    per_day: dict[int, Counter] = defaultdict(Counter)  # assignment → day → count
    for (day, _), assignment in taken.items():
        per_day[assignment][day] += 1
    days = sorted({day for day, _ in week.slots})
    left = unscheduled(needs, taken)
    placements = []

    def free_slots(need: Need, day: int):
        for slot_day, period in week.slots:
            if slot_day != day or (slot_day, period) in taken:
                continue
            if need.teacher is not None and (need.teacher, slot_day, period) in busy:
                continue
            yield slot_day, period

    order = sorted(left, key=lambda a: (-left[a], by_id[a].subject))
    for assignment in order:
        need = by_id[assignment]
        while left.get(assignment, 0) > 0:
            choice = None
            for limit in (max_per_day, len(week.slots)):
                ranked = sorted(days, key=lambda d: (per_day[assignment][d], d))
                for day in ranked:
                    if per_day[assignment][day] >= limit:
                        continue
                    choice = next(free_slots(need, day), None)
                    if choice:
                        break
                if choice:
                    break
            if choice is None:
                break  # no free slot for this teacher: stays unscheduled
            taken[choice] = assignment
            per_day[assignment][choice[0]] += 1
            if need.teacher is not None:
                busy.add((need.teacher, *choice))
            placements.append((*choice, assignment))
            left[assignment] -= 1
    return {"placed": placements, "left": {a: n for a, n in left.items() if n > 0}}

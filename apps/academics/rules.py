"""Checks for academic years, terms and grading scales. Pure Python: each returns a list of
problems (empty when fine) so the API can show them all at once."""

import math
from dataclasses import dataclass
from datetime import date
from itertools import pairwise


@dataclass(frozen=True)
class TermDates:
    name: str
    starts_on: date
    ends_on: date
    break_starts_on: date | None = None
    break_ends_on: date | None = None


def year_name_problems(name: str) -> list[str]:
    """'2026/2027' — two consecutive years."""
    parts = name.strip().split("/")
    if len(parts) != 2 or not all(p.isdigit() and len(p) == 4 for p in parts):
        return ["Write the academic year as 2026/2027."]
    if int(parts[1]) != int(parts[0]) + 1:
        return ["The second year must follow the first, like 2026/2027."]
    return []


def term_problems(starts_on: date, ends_on: date, terms: list[TermDates]) -> list[str]:
    problems = []
    if ends_on <= starts_on:
        problems.append("The year must end after it starts.")
    if (ends_on - starts_on).days > 400:
        problems.append("An academic year can’t be longer than about 13 months.")
    if not terms:
        problems.append("Add at least one term.")
    previous = None
    for term in terms:
        if term.ends_on <= term.starts_on:
            problems.append(f"{term.name} must end after it starts.")
        if term.starts_on < starts_on or term.ends_on > ends_on:
            problems.append(f"{term.name} must be inside the academic year.")
        if previous and term.starts_on <= previous.ends_on:
            problems.append(f"{term.name} must start after {previous.name} ends.")
        if (term.break_starts_on is None) != (term.break_ends_on is None):
            problems.append(f"Give both dates of the {term.name} mid-term break, or neither.")
        elif term.break_starts_on and term.break_ends_on:
            if term.break_ends_on < term.break_starts_on:
                problems.append(f"The {term.name} mid-term break must end after it starts.")
            if term.break_starts_on < term.starts_on or term.break_ends_on > term.ends_on:
                problems.append(f"The {term.name} mid-term break must be inside the term.")
        previous = term
    return problems


def week_of_term(term_starts_on: date, today: date) -> int:
    """'Week 12' in the header: week 1 is the week the term starts (Monday-based)."""
    start_monday = term_starts_on.toordinal() - term_starts_on.weekday()
    today_monday = today.toordinal() - today.weekday()
    return max(1, (today_monday - start_monday) // 7 + 1)


@dataclass(frozen=True)
class BandInput:
    grade: str
    low: int
    high: int


def band_problems(bands: list[BandInput]) -> list[str]:
    """Grades must cover 0–100 exactly once (screen 15: "Ranges cover 0 – 100 with no gaps")."""
    if not bands:
        return ["Add at least one grade."]
    problems = []
    seen = set()
    for band in bands:
        if not band.grade.strip():
            problems.append("Every grade needs a label.")
        elif band.grade.strip().lower() in seen:
            problems.append(f"Grade {band.grade} is listed twice.")
        seen.add(band.grade.strip().lower())
        if not (0 <= band.low <= band.high <= 100):
            problems.append(f"Grade {band.grade}: use scores from 0 to 100, lowest first.")
    if problems:
        return problems
    ordered = sorted(bands, key=lambda b: b.low)
    if ordered[0].low != 0:
        problems.append(f"No grade covers 0 – {ordered[0].low - 1}.")
    if ordered[-1].high != 100:
        problems.append(f"No grade covers {ordered[-1].high + 1} – 100.")
    for lower, upper in pairwise(ordered):
        if upper.low <= lower.high:
            problems.append(f"Grades {lower.grade} and {upper.grade} overlap.")
        elif upper.low > lower.high + 1:
            problems.append(f"No grade covers {lower.high + 1} – {upper.low - 1}.")
    return problems


def weight_problems(class_score: int, exam: int) -> list[str]:
    if not (0 <= class_score <= 100 and 0 <= exam <= 100):
        return ["Weights are percentages from 0 to 100."]
    if class_score + exam != 100:
        return [f"Class score and exam weights must add up to 100% (now {class_score + exam}%)."]
    return []


def round_score(score: float, rounding: str) -> float:
    if rounding == "up":
        return float(math.ceil(score))
    if rounding == "down":
        return float(math.floor(score))
    if rounding == "one_decimal":
        return math.floor(score * 10 + 0.5) / 10
    return float(math.floor(score + 0.5))  # nearest; .5 goes up (not banker's rounding)


def grade_for(score: float, bands: list[BandInput], rounding: str = "nearest") -> str | None:
    value = round_score(score, rounding)
    for band in bands:
        if band.low <= value <= band.high:
            return band.grade
    # one_decimal can land between bands (79.5 with 70–79 / 80–100): use the lower band.
    below = [b for b in bands if b.high < value]
    return max(below, key=lambda b: b.high).grade if below else None

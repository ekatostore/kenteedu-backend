"""Results rules with no database: how assessments add up to a subject total, grades,
positions, the gradebook's warnings and the exam timetable's clash check. Pure Python,
tested directly (tests/test_rules.py).

How a total is made (Ghana's "class score 30% + exam 70%", or the scale's own weights):
- Each counted assessment gets a share of the 100 marks. Assessments that count toward the
  class score share its weight (30); those that count toward the exam share the exam's (70).
- An assessment with its own weight ("Class test 3 · 10%") keeps it; the rest of the
  component is split equally between the assessments without one. If the given weights don't
  fill the component (or overflow it), they're scaled to fit.
- A student's contribution from an assessment is score ÷ maximum × share.
- "Absent" counts as 0. "Exempt" is left out, and the other assessments of that component
  share its weight. A missing score makes the total incomplete (no grade).
"""

from collections import Counter
from dataclasses import dataclass, field
from datetime import date, time

CLASS, EXAM, NONE = "class", "exam", "none"
COMPONENTS = {CLASS: "Class score", EXAM: "Exam", NONE: "Doesn’t count"}
KINDS = {
    "exam": "Exam",
    "class_test": "Class test",
    "project": "Project",
    "homework": "Homework",
    "assignment": "Assignment",
    "quiz": "Quiz",
}
ABSENT, EXEMPT = "absent", "exempt"
MARKS = {ABSENT: "Absent (counts as 0)", EXEMPT: "Exempt (left out)"}


@dataclass(frozen=True)
class Counted:
    """An assessment as the total sees it."""

    id: int
    component: str
    max_score: float
    weight: float | None = None  # percent of the total, or None for an equal share


def shares(assessments: list[Counted], *, class_weight: int, exam_weight: int) -> dict:
    """assessment id → share of the 100 marks (0 for "doesn't count")."""
    result = {a.id: 0.0 for a in assessments}
    for component, total in ((CLASS, class_weight), (EXAM, exam_weight)):
        group = [a for a in assessments if a.component == component]
        if not group:
            continue
        weighted = [a for a in group if a.weight]
        equal = [a for a in group if not a.weight]
        given = sum(a.weight for a in weighted)
        if equal and given < total:
            for a in weighted:
                result[a.id] = float(a.weight)
            for a in equal:
                result[a.id] = (total - given) / len(equal)
        elif weighted:  # only weighted ones, or they already fill the component: scale them
            for a in weighted:
                result[a.id] = a.weight * total / given
        else:
            for a in equal:
                result[a.id] = total / len(equal)
    return result


@dataclass
class Entry:
    value: float | None = None
    mark: str = ""  # "", "absent" or "exempt"


@dataclass
class Total:
    class_part: float | None
    exam_part: float | None
    total: float | None
    missing: list[int] = field(default_factory=list)  # assessment ids without a score


def subject_total(
    assessments: list[Counted], entries: dict[int, Entry], *, class_weight: int, exam_weight: int
) -> Total:
    """A student's total for one subject (0–100), with its two parts."""
    counted = [a for a in assessments if a.component in (CLASS, EXAM)]
    present = [a for a in counted if entries.get(a.id, Entry()).mark != EXEMPT]
    missing = [
        a.id
        for a in present
        if entries.get(a.id, Entry()).value is None and entries.get(a.id, Entry()).mark != ABSENT
    ]
    weights = shares(present, class_weight=class_weight, exam_weight=exam_weight)
    parts = {CLASS: 0.0, EXAM: 0.0}
    for a in present:
        entry = entries.get(a.id, Entry())
        value = (
            0.0 if entry.mark == ABSENT or entry.value is None else min(entry.value, a.max_score)
        )
        parts[a.component] += value / a.max_score * weights[a.id] if a.max_score else 0
    has = {c: any(a.component == c for a in present) for c in (CLASS, EXAM)}
    class_part = round(parts[CLASS], 2) if has[CLASS] else None
    exam_part = round(parts[EXAM], 2) if has[EXAM] else None
    total = None if missing or not present else round(parts[CLASS] + parts[EXAM], 2)
    return Total(class_part, exam_part, total, missing)


# --- grades and positions -----------------------------------------------------------------------


@dataclass(frozen=True)
class Band:
    grade: str
    low: int
    high: int
    remark: str = ""
    interpretation: str = ""


def band_for(score: float, bands: list[Band], rounding: str = "nearest") -> Band | None:
    from apps.academics.rules import BandInput, grade_for

    grade = grade_for(score, [BandInput(b.grade, b.low, b.high) for b in bands], rounding)
    return next((b for b in bands if b.grade == grade), None)


def ordinal(n: int) -> str:
    if 10 <= n % 100 <= 20:
        return f"{n}th"
    return f"{n}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th') }"


def positions(values: dict) -> dict:
    """key → position text ("1st", "3rd=" when tied). Keys with None aren't ranked."""
    ranked = sorted((v for v in values.values() if v is not None), reverse=True)
    first: dict[float, int] = {}
    for place, value in enumerate(ranked, start=1):
        first.setdefault(value, place)
    counts = Counter(ranked)
    return {
        key: ordinal(first[v]) + ("=" if counts[v] > 1 else "")
        for key, v in values.items()
        if v is not None
    }


def rounded(value: float | None, rounding: str) -> float | None:
    from apps.academics.rules import round_score

    return None if value is None else round_score(value, rounding)


# --- the gradebook's warnings -------------------------------------------------------------------


@dataclass(frozen=True)
class Problem:
    kind: str  # "over_max" or "missing"
    student: str
    assessment: str
    value: float | None = None
    max_score: float | None = None


def sheet_problems(rows: list[tuple[str, str, float | None, str, float]]) -> list[Problem]:
    """rows: (student name, assessment name, value, mark, max score) for counted cells."""
    found = []
    for student, assessment, value, mark, max_score in rows:
        if value is not None and value > max_score:
            found.append(Problem("over_max", student, assessment, value, max_score))
        elif value is None and mark not in (ABSENT, EXEMPT):
            found.append(Problem("missing", student, assessment))
    return found


def problems_sentence(problems: list[Problem]) -> str:
    """ "1 score is above the maximum (Nii Lartey · Project 12 / 10) and 1 score is missing."""
    over = [p for p in problems if p.kind == "over_max"]
    missing = [p for p in problems if p.kind == "missing"]
    parts = []
    if over:
        first = over[0]
        parts.append(
            f"{len(over)} score{' is' if len(over) == 1 else 's are'} above the maximum "
            f"({first.student} · {first.assessment} {first.value:g} / {first.max_score:g})"
        )
    if missing:
        parts.append(f"{len(missing)} score{' is' if len(missing) == 1 else 's are'} missing")
    return (" and ".join(parts) + ".") if parts else ""


# --- exam timetable -----------------------------------------------------------------------------


@dataclass(frozen=True)
class Paper:
    id: int
    subject: str
    day: date
    starts_at: time
    ends_at: time
    groups: frozenset  # the levels (or classes) sitting it
    invigilators: frozenset = frozenset()


def clashes(papers: list[Paper]) -> list[str]:
    """Sentences for any level or invigilator with two papers at the same time."""
    found = []
    for i, a in enumerate(papers):
        for b in papers[i + 1 :]:
            if a.day != b.day or not (a.starts_at < b.ends_at and b.starts_at < a.ends_at):
                continue
            when = f"{a.day:%a} {a.day.day} {a.day:%b}"
            for group in sorted(a.groups & b.groups, key=str):
                found.append(f"{group} has {a.subject} and {b.subject} at the same time on {when}.")
            for person in sorted(a.invigilators & b.invigilators, key=str):
                found.append(
                    f"{person} invigilates {a.subject} and {b.subject} at the same time on {when}."
                )
    return found

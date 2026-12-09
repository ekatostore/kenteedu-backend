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
    id: int
    component: str
    max_score: float
    weight: float | None = None


def shares(assessments: list[Counted], *, class_weight: int, exam_weight: int) -> dict:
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
        elif weighted:
            for a in weighted:
                result[a.id] = a.weight * total / given
        else:
            for a in equal:
                result[a.id] = total / len(equal)
    return result


@dataclass
class Entry:
    value: float | None = None
    mark: str = ""


@dataclass
class Total:
    class_part: float | None
    exam_part: float | None
    total: float | None
    missing: list[int] = field(default_factory=list)


def subject_total(
    assessments: list[Counted], entries: dict[int, Entry], *, class_weight: int, exam_weight: int
) -> Total:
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


@dataclass(frozen=True)
class Problem:
    kind: str
    student: str
    assessment: str
    value: float | None = None
    max_score: float | None = None


def sheet_problems(rows: list[tuple[str, str, float | None, str, float]]) -> list[Problem]:
    found = []
    for student, assessment, value, mark, max_score in rows:
        if value is not None and value > max_score:
            found.append(Problem("over_max", student, assessment, value, max_score))
        elif value is None and mark not in (ABSENT, EXEMPT):
            found.append(Problem("missing", student, assessment))
    return found


def problems_sentence(problems: list[Problem]) -> str:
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


@dataclass(frozen=True)
class Paper:
    id: int
    subject: str
    day: date
    starts_at: time
    ends_at: time
    groups: frozenset
    invigilators: frozenset = frozenset()


def clashes(papers: list[Paper]) -> list[str]:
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

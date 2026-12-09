from collections import Counter
from dataclasses import dataclass

GRADUATE = "graduate"
PROMOTE, REPEAT, LEAVE = "promote", "repeat", "leave"
OUTCOMES = {
    PROMOTE: "Promoted",
    REPEAT: "Repeating",
    LEAVE: "Leaving",
    GRADUATE: "Graduating",
}
MARKS = {PROMOTE: "Promote", REPEAT: "Repeat the year", LEAVE: "Leaving the school"}
RULES = {
    "all_unless_marked": "Promote everyone unless marked repeating",
    "by_results": "Promote students whose average reaches the pass mark",
}


@dataclass(frozen=True)
class ClassInfo:
    id: int
    level_id: int
    level_position: int
    section: str
    name: str


def default_targets(classes: list[ClassInfo]) -> dict[int, int | str | None]:
    by_level: dict[int, list[ClassInfo]] = {}
    positions: dict[int, int] = {}
    for c in classes:
        by_level.setdefault(c.level_id, []).append(c)
        positions[c.level_id] = c.level_position
    ladder = sorted(by_level, key=lambda level: (positions[level], level))
    targets: dict[int, int | str | None] = {}
    for c in classes:
        index = ladder.index(c.level_id)
        if index == len(ladder) - 1:
            targets[c.id] = GRADUATE
            continue
        options = sorted(by_level[ladder[index + 1]], key=lambda o: (o.section.lower(), o.id))
        same = [o for o in options if o.section.strip().lower() == c.section.strip().lower()]
        if same:
            targets[c.id] = same[0].id
        elif len(options) == 1:
            targets[c.id] = options[0].id
        else:
            targets[c.id] = options[0].id if options else None
    return targets


def outcome(
    *,
    mark: str | None,
    target,
    rule: str = "all_unless_marked",
    average: float | None = None,
    pass_mark: float | None = None,
) -> str:
    if mark == LEAVE:
        return LEAVE
    if mark == REPEAT:
        return REPEAT
    if (
        mark != PROMOTE
        and rule == "by_results"
        and pass_mark is not None
        and average is not None
        and average < pass_mark
    ):
        return REPEAT
    return GRADUATE if target == GRADUATE else PROMOTE


def summary(outcomes: list[str]) -> dict[str, int]:
    counts = Counter(outcomes)
    return {
        "promoted": counts[PROMOTE],
        "repeating": counts[REPEAT],
        "graduating": counts[GRADUATE],
        "leaving": counts[LEAVE],
        "total": len(outcomes),
    }


def plan_problems(
    sources: list[int], targets: dict[int, int | str | None], *, known_classes: set[int]
) -> list[str]:
    problems = []
    for class_id in sources:
        target = targets.get(class_id)
        if target is None:
            problems.append(f"Choose where class {class_id} moves to.")
        elif target != GRADUATE and target not in known_classes:
            problems.append(f"Class {class_id} moves to a class that doesn’t exist.")
    return problems

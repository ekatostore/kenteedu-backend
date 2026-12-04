"""Starting points for a school's structure (wizard step 4) and grading (step 2). Pure Python.

Each template is only a suggestion: applying one creates ordinary rows the school can change.
"""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class LevelTemplate:
    name: str  # "Primary 1"
    stage: str  # "Lower Primary" (shown on screen 06)
    group: str  # "kindergarten", "primary", "jhs", "shs" (the filters on Classes)
    sections: tuple[str, ...]
    capacity: int  # per class


def _levels(names, stage, group, sections, capacity):
    return tuple(LevelTemplate(n, stage, group, tuple(sections), capacity) for n in names)


CLASS_TEMPLATES: dict[str, dict] = {
    "ghana_basic": {
        "label": "Ghana Basic (KG – JHS)",
        "levels": (
            *_levels(["KG 1", "KG 2"], "Kindergarten", "kindergarten", "AB", 25),
            *_levels(
                ["Primary 1", "Primary 2", "Primary 3"], "Lower Primary", "primary", "ABC", 35
            ),
            *_levels(
                ["Primary 4", "Primary 5", "Primary 6"], "Upper Primary", "primary", "ABC", 35
            ),
            *_levels(["JHS 1", "JHS 2", "JHS 3"], "Junior High", "jhs", "AB", 40),
        ),
    },
    "senior_high": {
        "label": "Senior High",
        "levels": _levels(["SHS 1", "SHS 2", "SHS 3"], "Senior High", "shs", "ABCD", 45),
    },
    "primary_only": {
        "label": "Primary only",
        "levels": (
            *_levels(["Primary 1", "Primary 2", "Primary 3"], "Lower Primary", "primary", "AB", 35),
            *_levels(["Primary 4", "Primary 5", "Primary 6"], "Upper Primary", "primary", "AB", 35),
        ),
    },
    "pre_school": {
        "label": "Pre-school",
        "levels": (
            *_levels(["Crèche", "Nursery 1", "Nursery 2"], "Pre-school", "kindergarten", "A", 20),
            *_levels(["KG 1", "KG 2"], "Kindergarten", "kindergarten", "AB", 25),
        ),
    },
    "blank": {"label": "Blank", "levels": ()},
}

# The school types from the join form → the template the wizard suggests first.
TEMPLATE_FOR_SCHOOL_TYPE = {
    "preschool": "pre_school",
    "basic-jhs": "ghana_basic",
    "primary": "primary_only",
    "jhs": "ghana_basic",
    "shs": "senior_high",
    "basic-shs": "ghana_basic",
    "international": "ghana_basic",
}

STAGE_GROUPS = {
    "kindergarten": "Kindergarten",
    "primary": "Primary",
    "jhs": "JHS",
    "shs": "SHS",
    "other": "Other",
}

DEFAULT_DEPARTMENTS = (
    "Languages",
    "Mathematics",
    "Science",
    "Social Sciences",
    "Creative Arts",
    "ICT",
    "Physical Education",
)


@dataclass(frozen=True)
class Band:
    grade: str
    low: int
    high: int
    interpretation: str
    remark: str


GRADING_TEMPLATES: dict[str, dict] = {
    "ges_basic": {
        "name": "GES Basic (1 – 6)",
        "groups": ("primary", "jhs"),
        "bands": (
            Band("1", 80, 100, "Highest", "Excellent"),
            Band("2", 70, 79, "Higher", "Very good"),
            Band("3", 60, 69, "High", "Good"),
            Band("4", 50, 59, "High average", "Credit"),
            Band("5", 40, 49, "Average", "Pass"),
            Band("6", 0, 39, "Below average", "Needs support"),
        ),
    },
    "kg_descriptive": {
        "name": "KG descriptive",
        "groups": ("kindergarten",),
        "bands": (
            Band("A", 80, 100, "Exceeds expectations", "Excellent progress"),
            Band("B", 65, 79, "Meets expectations", "Good progress"),
            Band("C", 50, 64, "Approaching expectations", "Steady progress"),
            Band("D", 0, 49, "Beginning", "Needs support"),
        ),
    },
    "waec": {
        "name": "WAEC (A1 – F9)",
        "groups": ("shs",),
        "bands": (
            Band("A1", 75, 100, "Excellent", "Excellent"),
            Band("B2", 70, 74, "Very good", "Very good"),
            Band("B3", 65, 69, "Good", "Good"),
            Band("C4", 60, 64, "Credit", "Credit"),
            Band("C5", 55, 59, "Credit", "Credit"),
            Band("C6", 50, 54, "Credit", "Credit"),
            Band("D7", 45, 49, "Pass", "Pass"),
            Band("E8", 40, 44, "Pass", "Pass"),
            Band("F9", 0, 39, "Fail", "Needs support"),
        ),
    },
}

ROUNDING = {
    "nearest": "Nearest whole number",
    "up": "Always round up",
    "down": "Always round down",
    "one_decimal": "One decimal place",
}


@dataclass(frozen=True)
class SubjectTemplate:
    code: str
    name: str
    department: str
    from_level: str  # first grade level that takes it ("Primary 4"); "" = every level
    kind: str = "core"  # or "elective"
    periods: int = 4  # per week


# Ghana Basic (KG – JHS), following the GES/NaCCA curriculum (subjects & assignment, 06/03).
SUBJECT_TEMPLATES: dict[str, dict] = {
    "ghana_basic": {
        "label": "Ghana Basic (KG – JHS)",
        "subjects": (
            SubjectTemplate("MTH", "Mathematics", "Mathematics", "", periods=6),
            SubjectTemplate("ENG", "English Language", "Languages", "", periods=6),
            SubjectTemplate("SCI", "Integrated Science", "Science", "Primary 1", periods=5),
            SubjectTemplate("SOC", "Social Studies", "Social Sciences", "Primary 4"),
            SubjectTemplate("OWP", "Our World Our People", "Social Sciences", "KG 1", periods=3),
            SubjectTemplate("RME", "Religious & Moral Education", "Social Sciences", "", periods=2),
            SubjectTemplate("TWI", "Ghanaian Language (Twi)", "Languages", "", periods=3),
            SubjectTemplate("FRE", "French", "Languages", "Primary 4", "elective", 2),
            SubjectTemplate("ICT", "Computing", "ICT", "Primary 1", periods=2),
            SubjectTemplate("CAD", "Creative Arts & Design", "Creative Arts", "", periods=3),
            SubjectTemplate("CTC", "Career Technology", "Creative Arts", "JHS 1", periods=3),
            SubjectTemplate("PE", "Physical Education", "Physical Education", "", periods=2),
        ),
    },
    "senior_high": {
        "label": "Senior High (core subjects)",
        "subjects": (
            SubjectTemplate("CMT", "Core Mathematics", "Mathematics", "", periods=6),
            SubjectTemplate("ENG", "English Language", "Languages", "", periods=6),
            SubjectTemplate("ISC", "Integrated Science", "Science", "", periods=5),
            SubjectTemplate("SOC", "Social Studies", "Social Sciences", "", periods=4),
            SubjectTemplate("ICT", "ICT", "ICT", "", "elective", 2),
            SubjectTemplate("PE", "Physical Education", "Physical Education", "", "elective", 2),
        ),
    },
}
# "Our World Our People" is taught from KG 1 to Primary 3 only.
SUBJECT_LAST_LEVEL = {"OWP": "Primary 3"}


# The Ghana school ladder, for comparing level names ("Basic 7" is JHS 1).
_LADDER = [
    "creche",
    "nursery 1",
    "nursery 2",
    "kg 1",
    "kg 2",
    *[f"primary {n}" for n in range(1, 7)],
    *[f"jhs {n}" for n in range(1, 4)],
    *[f"shs {n}" for n in range(1, 4)],
]
_WORDS = {
    "kg": "kg",
    "kindergarten": "kg",
    "nursery": "nursery",
    "n": "nursery",
    "primary": "primary",
    "p": "primary",
    "class": "primary",
    "basic": "primary",
    "b": "primary",
    "jhs": "jhs",
    "jss": "jhs",
    "shs": "shs",
    "sss": "shs",
    "form": "shs",
}


def level_rank(name: str) -> int | None:
    """Where a level sits on the ladder: 'Primary 4', 'P4', 'Basic 4' → the same rank."""
    key = " ".join(name.lower().replace("-", " ").split())
    if key == "creche":
        return 0
    match = re.fullmatch(r"([a-z]+)\s*(\d+)", key)
    if match is None or match.group(1) not in _WORDS:
        return None
    word, number = _WORDS[match.group(1)], int(match.group(2))
    if word == "primary" and match.group(1) in {"basic", "b"} and 7 <= number <= 9:
        word, number = "jhs", number - 6
    canonical = f"{word} {number}"
    return _LADDER.index(canonical) if canonical in _LADDER else None


def subject_levels(item: SubjectTemplate, level_names: list[str]) -> list[str]:
    """Which of the school's levels take a template subject, in their order. [] = none
    (Career Technology in a primary-only school). Levels off the ladder ("Year 7") only get
    subjects taught at every level."""
    last_name = SUBJECT_LAST_LEVEL.get(item.code, "")
    low = level_rank(item.from_level) if item.from_level else None
    high = level_rank(last_name) if last_name else None
    chosen = []
    for name in level_names:
        rank = level_rank(name)
        if rank is None:
            if low is None and high is None:
                chosen.append(name)
            continue
        if (low is None or rank >= low) and (high is None or rank <= high):
            chosen.append(name)
    return chosen

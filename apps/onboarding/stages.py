"""The onboarding pipeline: which stage can follow which. Pure Python.

new → contacted → demo_booked → approved → school_created (Phase 3, the system only)
Any open stage can be declined; a declined request can be reopened (→ contacted).
"""

NEW = "new"
CONTACTED = "contacted"
DEMO_BOOKED = "demo_booked"
APPROVED = "approved"
SCHOOL_CREATED = "school_created"
DECLINED = "declined"

LABELS = {
    NEW: "New",
    CONTACTED: "Contacted",
    DEMO_BOOKED: "Demo booked",
    APPROVED: "Approved",
    SCHOOL_CREATED: "School created",
    DECLINED: "Declined",
}
CHOICES = list(LABELS.items())
OPEN = frozenset({NEW, CONTACTED, DEMO_BOOKED, APPROVED})
IN_PROGRESS = frozenset({CONTACTED, DEMO_BOOKED})

# Moves people can make from the console.
_MANUAL: dict[str, frozenset[str]] = {
    NEW: frozenset({CONTACTED, DEMO_BOOKED, APPROVED, DECLINED}),
    CONTACTED: frozenset({DEMO_BOOKED, APPROVED, DECLINED}),
    DEMO_BOOKED: frozenset({CONTACTED, APPROVED, DECLINED}),
    APPROVED: frozenset({DECLINED}),
    DECLINED: frozenset({CONTACTED}),
    SCHOOL_CREATED: frozenset(),
}
# Moves only the system makes (creating the school, Phase 3).
_SYSTEM: dict[str, frozenset[str]] = {APPROVED: frozenset({SCHOOL_CREATED})}


def label(stage: str) -> str:
    return LABELS.get(stage, stage)


def next_stages(stage: str, *, by_system: bool = False) -> list[str]:
    allowed = set(_MANUAL.get(stage, frozenset()))
    if by_system:
        allowed |= _SYSTEM.get(stage, frozenset())
    return [candidate for candidate in LABELS if candidate in allowed]


def can_move(current: str, target: str, *, by_system: bool = False) -> bool:
    return target in next_stages(current, by_system=by_system)


# The timestamp field set when a request enters each stage.
TIMESTAMP_FIELDS = {
    CONTACTED: "contacted_at",
    DEMO_BOOKED: "demo_booked_at",
    APPROVED: "approved_at",
    SCHOOL_CREATED: "school_created_at",
    DECLINED: "declined_at",
}

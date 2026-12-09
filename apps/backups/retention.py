from dataclasses import dataclass
from datetime import date, datetime, timedelta

SCHEDULED = "scheduled"
ARCHIVE = "archive"


@dataclass(frozen=True)
class Item:
    id: int
    created_at: datetime
    kind: str


@dataclass(frozen=True)
class Policy:
    daily: int = 14
    weekly: int = 8
    monthly: int = 12
    other_days: int = 30


def _monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _month_index(day: date) -> int:
    return day.year * 12 + day.month - 1


DEFAULT = Policy()


def _other_kept(item: Item, today: date, policy: Policy) -> bool:
    if item.kind == ARCHIVE:
        return True
    return item.kind != SCHEDULED and (today - item.created_at.date()).days < policy.other_days


def keep(items: list[Item], *, today: date, policy: Policy = DEFAULT) -> set[int]:
    kept: set[int] = set()
    scheduled = sorted(
        (i for i in items if i.kind == SCHEDULED), key=lambda i: i.created_at, reverse=True
    )
    if scheduled:
        kept.add(scheduled[0].id)
    seen_days, seen_weeks, seen_months = set(), set(), set()
    for item in scheduled:
        day = item.created_at.date()
        if (today - day).days < policy.daily and day not in seen_days:
            seen_days.add(day)
            kept.add(item.id)
        week = _monday(day)
        if (_monday(today) - week).days // 7 < policy.weekly and week not in seen_weeks:
            seen_weeks.add(week)
            kept.add(item.id)
        month = _month_index(day)
        if _month_index(today) - month < policy.monthly and month not in seen_months:
            seen_months.add(month)
            kept.add(item.id)
    kept |= {item.id for item in items if _other_kept(item, today, policy)}
    return kept


def to_delete(items: list[Item], *, today: date, policy: Policy = DEFAULT) -> set[int]:
    return {i.id for i in items} - keep(items, today=today, policy=policy)

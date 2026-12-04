"""Which backups to keep. Pure Python.

Nightly backups: the newest of each of the last 14 days, of each of the last 8 weeks and of
each of the last 12 months (all settings), and always the newest one. Manual, pre-restore
and drill backups: 30 days. A school's archive backup is never deleted here; only an
explicit purge removes it.
"""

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
    for item in scheduled:  # newest first, so the first of each bucket is its newest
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

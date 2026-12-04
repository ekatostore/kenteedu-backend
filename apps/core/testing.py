"""Helpers for tests (not used by the app itself)."""

from datetime import date, timedelta


def next_working_day(start: date | None = None) -> date:
    """The first Monday–Friday after `start` (default: today in Ghana)."""
    from django.utils import timezone

    day = (start or timezone.localdate()) + timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day

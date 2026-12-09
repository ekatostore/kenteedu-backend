from datetime import date, timedelta


def next_working_day(start: date | None = None) -> date:
    from django.utils import timezone

    day = (start or timezone.localdate()) + timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day

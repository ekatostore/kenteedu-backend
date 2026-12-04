from datetime import date, datetime, time

import pytest

from apps.onboarding.scheduling import Slot, SlotError, check_slot, overlaps

MONDAY = date(2026, 11, 30)


def check(**overrides):
    values = {
        "day": MONDAY,
        "start": time(9, 30),
        "duration_minutes": 30,
        "today": date(2026, 11, 26),
    }
    values.update(overrides)
    check_slot(**values)


def test_a_normal_morning_slot_is_fine():
    check()
    check(start=time(16, 0), duration_minutes=60)  # ends exactly at 17:00


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"duration_minutes": 20}, "duration_minutes"),
        ({"day": date(2026, 11, 25)}, "date"),
        ({"day": date(2027, 6, 1)}, "date"),
        ({"day": date(2026, 11, 28)}, "date"),  # Saturday
        ({"start": time(9, 10)}, "start_time"),
        ({"start": time(7, 45)}, "start_time"),
        ({"start": time(16, 30), "duration_minutes": 45}, "start_time"),
    ],
)
def test_rejected_slots(overrides, field):
    with pytest.raises(SlotError) as caught:
        check(**overrides)
    assert caught.value.field == field


def test_times_already_past_today():
    with pytest.raises(SlotError):
        check(day=MONDAY, today=MONDAY, start=time(9, 0), now_time=time(10, 0))
    check(day=MONDAY, today=MONDAY, start=time(11, 0), now_time=time(10, 0))


def test_overlaps():
    def slot(h1, m1, h2, m2):
        return Slot(datetime(2026, 11, 30, h1, m1), datetime(2026, 11, 30, h2, m2))

    assert overlaps(slot(9, 0, 9, 30), slot(9, 15, 9, 45))
    assert not overlaps(slot(9, 0, 9, 30), slot(9, 30, 10, 0))  # back to back is fine
    assert overlaps(slot(9, 0, 11, 0), slot(9, 30, 10, 0))

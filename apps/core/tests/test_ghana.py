from datetime import date

import pytest

from apps.core.ghana import (
    format_ghana_phone,
    format_long_date,
    format_short_date,
    is_ghana_phone,
    is_weekend,
    mask_ghana_phone,
    to_e164_ghana_phone,
)


@pytest.mark.parametrize(
    "raw",
    [
        "0248135520",
        "024 813 5520",
        "024-813-5520",
        "(024) 813 5520",
        "+233 24 813 5520",
        "233248135520",
        "+233248135520",
        "0302 123 456",
    ],
)
def test_accepts_ghana_numbers(raw):
    assert is_ghana_phone(raw)


@pytest.mark.parametrize(
    "raw", ["", "12345", "0148135520", "0648135520", "024813552", "02481355201", "+44 20 7946 0958"]
)
def test_rejects_other_numbers(raw):
    assert not is_ghana_phone(raw)
    assert to_e164_ghana_phone(raw) is None


def test_normalises_to_e164():
    assert to_e164_ghana_phone("024 813 5520") == "+233248135520"
    assert to_e164_ghana_phone("+233 55 123 4567") == "+233551234567"


def test_formats_and_masks_for_people():
    assert format_ghana_phone("+233248135520") == "024 813 5520"
    assert format_ghana_phone("+447946000000") == "+447946000000"
    assert mask_ghana_phone("+233248135520") == "024 ••• ••20"


def test_dates_without_leading_zeros_on_every_platform():
    assert format_long_date(date(2026, 12, 1)) == "Tuesday 1 December"
    assert format_short_date(date(2026, 12, 1)) == "Tue 1 Dec"


def test_weekends():
    assert is_weekend(date(2026, 11, 28))  # Saturday
    assert not is_weekend(date(2026, 11, 30))  # Monday

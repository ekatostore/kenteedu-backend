"""Pure rules: no database."""

from datetime import date

from apps.attendance import rules

TERM = rules.TermDates(date(2026, 9, 8), date(2026, 12, 18), date(2026, 10, 26), date(2026, 10, 30))
WEEKDAYS = [0, 1, 2, 3, 4]
TODAY = date(2026, 11, 26)  # a Thursday


def _problem(day):
    return rules.date_problem(day, today=TODAY, term=TERM, school_days=WEEKDAYS)


def test_which_days_take_a_register():
    assert _problem(date(2026, 11, 23)) is None  # Monday, in term
    assert _problem(TODAY) is None
    assert "future" in _problem(date(2026, 11, 27))
    assert "isn’t in a term" in _problem(date(2026, 9, 7))
    assert "mid-term break" in _problem(date(2026, 10, 27))
    assert _problem(date(2026, 11, 22)) == "Sunday isn’t a school day."
    no_term = rules.date_problem(TODAY, today=TODAY, term=None, school_days=WEEKDAYS)
    assert "isn’t in a term" in no_term


def test_changing_a_submitted_register():
    assert rules.can_change(date(2026, 11, 20), TODAY, window_days=7, whole_school=False)
    assert not rules.can_change(date(2026, 11, 10), TODAY, window_days=7, whole_school=False)
    assert rules.can_change(date(2026, 11, 10), TODAY, window_days=7, whole_school=True)


def test_rates_leave_excused_marks_out():
    assert rules.rate({"present": 34, "late": 2, "absent": 1, "excused": 1}) == 97.3
    assert rules.rate({"excused": 3}) is None
    assert rules.rate({}) is None
    assert rules.rate({"present": 1, "absent": 1}) == 50.0


def test_days_lost_with_two_registers_a_day():
    assert rules.days_lost(7, 1) == 7
    assert rules.days_lost(7, 2) == 3.5
    assert rules.days_lost(8, 2) == 4


def test_term_weeks():
    assert rules.week_of(TERM.starts_on, date(2026, 9, 8)) == 1
    assert rules.week_of(TERM.starts_on, date(2026, 9, 13)) == 1  # same week (Sunday)
    assert rules.week_of(TERM.starts_on, date(2026, 9, 14)) == 2
    assert rules.week_of(TERM.starts_on, date(2026, 11, 23)) == 12


def test_summary_for_the_report():
    rows = [
        (date(2026, 11, 23), "present", 30),
        (date(2026, 11, 23), "late", 6),
        (date(2026, 11, 23), "absent", 4),
        (date(2026, 11, 24), "present", 38),
        (date(2026, 11, 24), "late", 1),
        (date(2026, 11, 24), "absent", 1),
    ]
    summary = rules.summarise(rows, term_start=TERM.starts_on, registers_per_day=1)
    assert summary["counts"] == {"present": 68, "absent": 5, "late": 7, "excused": 0}
    assert summary["rate"] == 93.8
    assert summary["days_lost"] == 5 and summary["late"] == 7
    assert summary["late_peak_day"] == "Monday"
    assert summary["weekly"] == [{"week": 12, "label": "W12", "rate": 93.8}]
    assert [d["name"] for d in summary["by_weekday"]] == ["Monday", "Tuesday"]
    assert summary["by_weekday"][0]["rate"] == 90.0

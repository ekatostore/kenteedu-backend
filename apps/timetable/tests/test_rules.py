"""Pure rules: no database."""

from datetime import time

from apps.timetable import rules
from apps.timetable.rules import Need, PeriodInput, Week


def test_the_default_day_is_valid():
    assert rules.check_day(list(rules.DEFAULT_DAY), list(rules.DEFAULT_DAYS)) == []
    lessons = [p for p in rules.DEFAULT_DAY if p.kind == rules.LESSON]
    assert len(lessons) == 6


def test_school_day_problems():
    overlapping = [PeriodInput(time(8), time(9)), PeriodInput(time(8, 30), time(9, 30))]
    assert "starts before" in rules.check_day(overlapping, [0])[0]
    backwards = [PeriodInput(time(9), time(8))]
    assert rules.check_day(backwards, [0]) == ["Period 1 must end after it starts."]
    only_breaks = [PeriodInput(time(9), time(10), "break")]
    assert rules.check_day(only_breaks, [0]) == ["Add at least one lesson period."]
    assert rules.check_day([PeriodInput(time(8), time(9))], []) == [
        "Choose at least one school day."
    ]
    assert rules.check_day([PeriodInput(time(8), time(9))], [0, 0]) == [
        "Each day can be chosen once."
    ]


def _week(days=5, periods=6, **extra):
    return Week(slots=[(d, p) for d in range(days) for p in range(periods)], **extra)


def test_unscheduled_counts():
    needs = [Need(1, "Maths", 10, 5), Need(2, "French", None, 2)]
    placed = {(0, 0): 1, (1, 0): 1, (2, 0): 2}
    assert rules.unscheduled(needs, placed) == {1: 3, 2: 1}


def test_auto_fill_spreads_lessons_through_the_week():
    needs = [Need(1, "Maths", 10, 5), Need(2, "English", 11, 5), Need(3, "Science", 12, 4)]
    result = rules.auto_fill(needs, _week())
    assert result["left"] == {}
    days_for = {a: sorted(d for d, _, x in result["placed"] if x == a) for a in (1, 2, 3)}
    assert days_for[1] == [0, 1, 2, 3, 4]  # Maths once a day
    assert len(set(days_for[3])) == 4  # Science on four different days
    slots = [(d, p) for d, p, _ in result["placed"]]
    assert len(slots) == len(set(slots))  # never two lessons in one slot


def test_auto_fill_avoids_teacher_clashes_and_keeps_placed_lessons():
    needs = [Need(1, "Maths", 10, 2)]
    # Mr Mensah (10) teaches another class in every period on Monday and Tuesday.
    busy = {(10, d, p) for d in (0, 1) for p in range(6)}
    week = _week(placed={(2, 0): 99}, teacher_busy=busy)
    result = rules.auto_fill(needs, week)
    assert all(d >= 2 for d, _, _ in result["placed"])
    assert (2, 0) not in [(d, p) for d, p, _ in result["placed"]]


def test_auto_fill_reports_what_it_could_not_place():
    needs = [Need(1, "Maths", 10, 3)]
    busy = {(10, d, p) for d in range(5) for p in range(6)} - {(10, 4, 5)}
    result = rules.auto_fill(needs, _week(teacher_busy=busy))
    assert result["placed"] == [(4, 5, 1)]
    assert result["left"] == {1: 2}


def test_auto_fill_doubles_up_only_when_it_must():
    needs = [Need(1, "Maths", None, 4)]
    result = rules.auto_fill(needs, _week(days=2, periods=3))
    per_day = [sum(1 for d, _, _ in result["placed"] if d == day) for day in (0, 1)]
    assert per_day == [2, 2] and result["left"] == {}
    many = rules.auto_fill([Need(1, "Maths", None, 5)], _week(days=2, periods=3))
    assert len(many["placed"]) == 5  # goes past two a day when the week is too short

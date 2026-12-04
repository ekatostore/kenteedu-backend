"""Pure tests for dashboard wording and arithmetic."""

from datetime import UTC, date, datetime, time

from apps.dashboards import rules


def test_greetings():
    assert rules.admin_greeting("Mrs.", "Owusu", "Ama") == "Akwaaba, Madam Owusu."
    assert rules.admin_greeting("Dr.", "Asante", "Kwame") == "Akwaaba, Dr. Asante."
    assert rules.admin_greeting("", "Owusu", "Ama") == "Akwaaba, Ama."
    morning = rules.teacher_greeting("Mr.", "Mensah", "Kojo", time(7, 50))
    assert morning == "Good morning, Mr. Mensah."
    assert rules.teacher_greeting("", "Mensah", "Kojo", time(14, 0)) == "Good afternoon, Kojo."
    assert rules.parent_greeting("Grace", time(19, 0)) == "Good evening, Grace"
    assert rules.student_greeting("Efua") == "Hi Efua!"


def test_lines():
    assert rules.lessons_line(4, 1) == "You have 4 lessons today and one register to take."
    assert rules.lessons_line(1, 0) == "You have 1 lesson today."
    assert rules.lessons_line(0, 2) == "No lessons today and two registers to take."
    now = datetime(2026, 11, 23, 9, 35, tzinfo=UTC)
    lesson = {
        "subject": "English",
        "teacher": "Mrs. Ofori",
        "room": "Room 14",
        "starts_at": time(9, 45),
    }
    assert rules.next_lesson_line(lesson, now) == (
        "English with Mrs. Ofori starts in 10 minutes in Room 14."
    )
    assert rules.next_lesson_line({**lesson, "starts_at": time(11, 30)}, now) == (
        "English with Mrs. Ofori starts at 11:30 in Room 14."
    )
    assert rules.next_lesson_line({**lesson, "starts_at": time(9, 0)}, now) == (
        "English with Mrs. Ofori is on now in Room 14."
    )
    assert rules.next_lesson_line(None, now) is None


def test_numbers():
    assert rules.percent(1203, 1248) == 96.4
    assert rules.percent(1, 0) is None
    assert rules.week_of(date(2026, 11, 26)) == (date(2026, 11, 23), date(2026, 11, 29))
    assert rules.fee_buckets([(100, 100), (100, 40), (100, 0), (100, 120)]) == {
        "paid_in_full": 2,
        "part_paid": 1,
        "not_paid": 1,
    }
    assert rules.lesson_state(time(8), time(8, 40), time(8, 10), first_upcoming=False) == "now"
    assert rules.lesson_state(time(9), time(9, 40), time(8, 10), first_upcoming=True) == "next"
    assert rules.lesson_state(time(10), time(10, 40), time(8, 10), first_upcoming=False) == "later"
    assert rules.lesson_state(time(7), time(7, 40), time(8, 10), first_upcoming=False) == "done"

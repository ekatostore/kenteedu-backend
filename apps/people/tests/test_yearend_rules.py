"""Pure tests: promotion targets and outcomes, ID card layout and QR tokens, school days."""

from datetime import date

import pytest

from apps.attendance.rules import TermDates, school_days_in
from apps.people import idcard_rules as cards
from apps.people import promotion_rules as p

KG2A = p.ClassInfo(1, 10, 2, "A", "KG 2A")
P1A = p.ClassInfo(2, 11, 3, "A", "Primary 1A")
P1B = p.ClassInfo(3, 11, 3, "B", "Primary 1B")
P6A = p.ClassInfo(4, 16, 8, "A", "Primary 6A")
JHS1 = p.ClassInfo(5, 17, 9, "Gold", "JHS 1 Gold")
JHS3A = p.ClassInfo(6, 19, 11, "A", "JHS 3A")
KG2C = p.ClassInfo(7, 10, 2, "C", "KG 2C")


def test_classes_move_up_the_ladder():
    targets = p.default_targets([KG2A, KG2C, P1A, P1B, P6A, JHS1, JHS3A])
    assert targets[KG2A.id] == P1A.id  # same section
    assert targets[KG2C.id] == P1A.id  # no "C": the first section, to be checked by staff
    assert targets[P1B.id] == P6A.id  # the next level that has classes (levels 4–7 have none)
    assert targets[P6A.id] == JHS1.id  # the only class on the next level
    assert targets[JHS1.id] == JHS3A.id
    assert targets[JHS3A.id] == p.GRADUATE  # the top level graduates


def test_outcomes():
    assert p.outcome(mark=None, target=2) == p.PROMOTE
    assert p.outcome(mark=None, target=p.GRADUATE) == p.GRADUATE
    assert p.outcome(mark="repeat", target=2) == p.REPEAT
    assert p.outcome(mark="leave", target=p.GRADUATE) == p.LEAVE
    by_results = {"rule": "by_results", "pass_mark": 40.0}
    assert p.outcome(mark=None, target=2, average=38.5, **by_results) == p.REPEAT
    assert p.outcome(mark=None, target=2, average=40.0, **by_results) == p.PROMOTE
    assert p.outcome(mark=None, target=2, average=None, **by_results) == p.PROMOTE  # no results
    assert p.outcome(mark="promote", target=2, average=12.0, **by_results) == p.PROMOTE
    # The ordinary rule ignores averages.
    assert p.outcome(mark=None, target=2, average=12.0, pass_mark=40.0) == p.PROMOTE


def test_summary_and_plan_problems():
    counts = p.summary([p.PROMOTE, p.PROMOTE, p.REPEAT, p.GRADUATE, p.LEAVE])
    assert counts == {"promoted": 2, "repeating": 1, "graduating": 1, "leaving": 1, "total": 5}
    problems = p.plan_problems([1, 2, 3], {1: 5, 2: p.GRADUATE, 3: None}, known_classes={5})
    assert len(problems) == 1 and "Choose" in problems[0]
    assert p.plan_problems([1], {1: 99}, known_classes={5})


def test_a4_layout_fits_and_backs_mirror():
    fronts = cards.positions("a4")
    assert len(fronts) == 8 == cards.page("a4").per_page
    for x, y in fronts:
        assert x > 0 and x + cards.CARD_W < cards.A4_W
        assert y > 0 and y + cards.CARD_H < cards.A4_H
    backs = cards.positions("a4", back=True)
    assert backs[0] == fronts[1] and backs[1] == fronts[0]  # mirrored left-right
    assert cards.positions("card") == [(0.0, 0.0)]
    assert cards.chunks(list(range(10)), 8) == [list(range(8)), [8, 9]]
    assert cards.chunks([], 8) == [[]]


def test_qr_tokens_are_signed():
    token = cards.card_token(
        "s3cret", school="northbridge", admission_number="NB-2024-0193", year="2026/27"
    )
    assert token.startswith("KE1:northbridge:NB-2024-0193:2026/27:")
    assert cards.read_token("s3cret", token) == {
        "school": "northbridge",
        "admission_number": "NB-2024-0193",
        "year": "2026/27",
    }
    forged = token.replace("0193", "0194")
    assert cards.read_token("s3cret", forged) is None
    assert cards.read_token("other", token) is None
    assert cards.read_token("s3cret", "hello") is None


def test_card_text():
    assert cards.valid_to(date(2027, 7, 23)) == "Jul 2027"
    assert cards.initials("efua", "Boateng") == "EB"


@pytest.mark.parametrize(
    ("until", "expected"),
    [(date(2026, 9, 18), 5), (date(2026, 12, 31), 15), (date(2026, 9, 1), 0)],
)
def test_school_days_in_a_term(until, expected):
    # Mon 14 Sep – Fri 9 Oct 2026 (4 weeks), with a mid-term break 28 Sep – 2 Oct.
    term = TermDates(date(2026, 9, 14), date(2026, 10, 9), date(2026, 9, 28), date(2026, 10, 2))
    days = school_days_in(term, [0, 1, 2, 3, 4], until=until)
    assert len(days) == expected
    assert date(2026, 9, 28) not in days and date(2026, 9, 19) not in days  # break, Saturday

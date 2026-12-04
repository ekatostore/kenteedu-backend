"""Pure rules: no database."""

from datetime import date, time

import pytest

from apps.exams import rules
from apps.exams.rules import Band, Counted, Entry, Paper

# The gradebook on screen 06/07: three class assessments out of 10, an exam out of 70.
GRADEBOOK = [
    Counted(1, "class", 10),
    Counted(2, "class", 10),
    Counted(3, "class", 10),
    Counted(4, "exam", 70),
]
GES = [
    Band("1", 80, 100, "Excellent"),
    Band("2", 70, 79, "Very good"),
    Band("3", 60, 69),
    Band("4", 50, 59, "Needs support"),
    Band("5", 40, 49),
    Band("6", 0, 39),
]


def _total(entries, assessments=GRADEBOOK, cw=30, ew=70):
    return rules.subject_total(
        assessments,
        {k: Entry(*v) if isinstance(v, tuple) else Entry(v) for k, v in entries.items()},
        class_weight=cw,
        exam_weight=ew,
    )


def test_equal_shares_fill_each_component():
    assert rules.shares(GRADEBOOK, class_weight=30, exam_weight=70) == {
        1: 10.0,
        2: 10.0,
        3: 10.0,
        4: 70.0,
    }


def test_given_weights_and_equal_shares_mix():
    mixed = [
        Counted(1, "class", 20, 10),
        Counted(2, "class", 10),
        Counted(3, "class", 10),
        Counted(4, "exam", 100),
        Counted(5, "none", 10),
    ]
    assert rules.shares(mixed, class_weight=30, exam_weight=70) == {
        1: 10.0,
        2: 10.0,
        3: 10.0,
        4: 70.0,
        5: 0.0,
    }
    short = [Counted(1, "class", 10, 10), Counted(2, "class", 10, 5)]
    assert rules.shares(short, class_weight=30, exam_weight=70) == {1: 20.0, 2: 10.0}
    over = [Counted(1, "class", 10, 40), Counted(2, "class", 10, 20), Counted(3, "class", 10)]
    assert rules.shares(over, class_weight=30, exam_weight=70) == {1: 20.0, 2: 10.0, 3: 0.0}


def test_the_totals_on_the_gradebook_screen():
    efua = _total({1: 9, 2: 9, 3: 9, 4: 64})
    assert (efua.class_part, efua.exam_part, efua.total) == (27.0, 64.0, 91.0)
    kofi = _total({1: 5, 2: 6, 3: 7, 4: 39})
    assert kofi.total == 57.0
    yaw = _total({1: 6, 2: 7, 3: 7})  # no exam score yet
    assert yaw.total is None and yaw.missing == [4] and yaw.class_part == 20.0


def test_a_score_above_the_maximum_counts_as_the_maximum():
    nii = _total({1: 7, 2: 7, 3: 12, 4: 55})  # project 12 / 10, flagged separately
    assert nii.total == 79.0


def test_absent_counts_as_zero_and_exempt_is_left_out():
    absent = _total({1: (None, "absent"), 2: 8, 3: 8, 4: 60})
    assert absent.total == 76.0
    exempt = _total({1: (None, "exempt"), 2: 8, 3: 8, 4: 60})
    assert exempt.class_part == 24.0 and exempt.total == 84.0  # 8/10 on the other two


def test_exam_out_of_100_scaled_to_70():
    scaled = _total({1: 10, 4: 50}, [Counted(1, "class", 10), Counted(4, "exam", 100)])
    assert (scaled.class_part, scaled.exam_part, scaled.total) == (30.0, 35.0, 65.0)


def test_grades_and_remarks():
    assert rules.band_for(91, GES).grade == "1"
    assert rules.band_for(79.6, GES).grade == "1"  # rounds to 80
    assert rules.band_for(57, GES).remark == "Needs support"
    assert rules.band_for(79.6, GES, "down").grade == "2"


@pytest.mark.parametrize(
    ("n", "text"),
    [
        (1, "1st"),
        (2, "2nd"),
        (3, "3rd"),
        (4, "4th"),
        (11, "11th"),
        (12, "12th"),
        (13, "13th"),
        (21, "21st"),
        (22, "22nd"),
        (101, "101st"),
        (111, "111th"),
    ],
)
def test_ordinals(n, text):
    assert rules.ordinal(n) == text


def test_positions_with_ties():
    assert rules.positions({"a": 91, "b": 88, "c": 88, "d": 70, "e": None}) == {
        "a": "1st",
        "b": "2nd=",
        "c": "2nd=",
        "d": "4th",
    }


def test_gradebook_warning_sentence():
    problems = rules.sheet_problems(
        [
            ("Nii Lartey", "Project", 12, "", 10),
            ("Yaw Darko", "Exam", None, "", 70),
            ("Esi Badu", "Exam", None, "absent", 70),
        ]
    )
    assert [p.kind for p in problems] == ["over_max", "missing"]
    assert rules.problems_sentence(problems) == (
        "1 score is above the maximum (Nii Lartey · Project 12 / 10) and 1 score is missing."
    )
    assert rules.problems_sentence([]) == ""


def test_exam_timetable_clashes():
    day = date(2026, 12, 1)
    papers = [
        Paper(
            1,
            "Mathematics",
            day,
            time(8),
            time(10),
            frozenset({"JHS 1", "JHS 2"}),
            frozenset({"Mensah"}),
        ),
        Paper(2, "Twi", day, time(11), time(12, 30), frozenset({"JHS 1"}), frozenset({"Mensah"})),
        Paper(3, "French", day, time(9, 30), time(11), frozenset({"JHS 2"}), frozenset({"Ofori"})),
    ]
    assert rules.clashes(papers) == [
        "JHS 2 has Mathematics and French at the same time on Tue 1 Dec."
    ]
    back_to_back = [
        papers[0],
        Paper(4, "English", day, time(10), time(11), frozenset({"JHS 1"}), frozenset({"Mensah"})),
    ]
    assert rules.clashes(back_to_back) == []

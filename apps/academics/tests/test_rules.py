"""Pure rules: no database."""

import struct
import zlib
from datetime import date

import pytest

from apps.academics import rules, templates
from apps.academics.rules import BandInput, TermDates
from apps.school import logos, modules


def _terms():
    return [
        TermDates(
            "Term 1", date(2026, 9, 8), date(2026, 12, 18), date(2026, 10, 26), date(2026, 10, 30)
        ),
        TermDates("Term 2", date(2027, 1, 12), date(2027, 4, 2)),
        TermDates("Term 3", date(2027, 4, 27), date(2027, 7, 23)),
    ]


def test_the_designs_year_is_fine():
    assert rules.year_name_problems("2026/2027") == []
    assert rules.term_problems(date(2026, 9, 8), date(2027, 7, 23), _terms()) == []


@pytest.mark.parametrize("name", ["2026", "2026/2028", "26/27", "2026-2027"])
def test_bad_year_names(name):
    assert rules.year_name_problems(name)


def test_term_problems():
    terms = _terms()
    terms[1] = TermDates("Term 2", date(2026, 12, 1), date(2027, 4, 2))  # overlaps term 1
    terms[2] = TermDates("Term 3", date(2027, 4, 27), date(2027, 8, 30))  # after the year
    problems = rules.term_problems(date(2026, 9, 8), date(2027, 7, 23), terms)
    assert problems == [
        "Term 2 must start after Term 1 ends.",
        "Term 3 must be inside the academic year.",
    ]
    half_break = [TermDates("Term 1", date(2026, 9, 8), date(2026, 12, 18), date(2026, 10, 26))]
    assert "or neither" in rules.term_problems(date(2026, 9, 8), date(2027, 7, 23), half_break)[0]


def test_week_of_term():
    assert rules.week_of_term(date(2026, 9, 8), date(2026, 9, 8)) == 1
    assert rules.week_of_term(date(2026, 9, 8), date(2026, 9, 14)) == 2  # the next Monday
    assert rules.week_of_term(date(2026, 9, 8), date(2026, 11, 26)) == 12
    assert rules.week_of_term(date(2026, 9, 8), date(2026, 9, 1)) == 1


@pytest.mark.parametrize("key", list(templates.GRADING_TEMPLATES))
def test_grading_templates_cover_0_to_100(key):
    bands = [BandInput(b.grade, b.low, b.high) for b in templates.GRADING_TEMPLATES[key]["bands"]]
    assert rules.band_problems(bands) == []


def test_band_problems():
    assert rules.band_problems([BandInput("1", 50, 100), BandInput("2", 0, 40)]) == [
        "No grade covers 41 – 49."
    ]
    assert rules.band_problems([BandInput("1", 40, 100), BandInput("2", 0, 50)]) == [
        "Grades 2 and 1 overlap."
    ]
    assert rules.band_problems([BandInput("1", 10, 100)]) == ["No grade covers 0 – 9."]
    assert rules.band_problems([BandInput("A", 0, 100), BandInput("a", 0, 100)])[0].endswith(
        "listed twice."
    )


def test_weights_and_grades():
    assert rules.weight_problems(30, 70) == []
    assert "add up to 100%" in rules.weight_problems(40, 70)[0]
    bands = [
        BandInput(b.grade, b.low, b.high) for b in templates.GRADING_TEMPLATES["ges_basic"]["bands"]
    ]
    assert rules.grade_for(79.5, bands) == "1"  # rounds to 80
    assert rules.grade_for(79.5, bands, "down") == "2"
    assert rules.grade_for(79.5, bands, "one_decimal") == "2"
    assert rules.grade_for(0, bands) == "6"


def test_class_templates():
    basic = templates.CLASS_TEMPLATES["ghana_basic"]["levels"]
    assert [lvl.name for lvl in basic][:3] == ["KG 1", "KG 2", "Primary 1"]
    assert sum(len(lvl.sections) for lvl in basic) == 2 * 2 + 6 * 3 + 3 * 2
    for key in templates.TEMPLATE_FOR_SCHOOL_TYPE.values():
        assert key in templates.CLASS_TEMPLATES


def _png(width, height) -> bytes:
    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    chunk = b"IHDR" + header
    return (
        logos.PNG_SIGNATURE
        + struct.pack(">I", len(header))
        + chunk
        + struct.pack(">I", zlib.crc32(chunk))
    )


def test_logos():
    assert logos.inspect(_png(512, 512)) == logos.Logo("image/png", 512, 512)
    with pytest.raises(logos.LogoError, match="square"):
        logos.inspect(_png(800, 400))
    with pytest.raises(logos.LogoError, match="at least 512"):
        logos.inspect(_png(256, 256))
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect width="10"/></svg>'
    assert logos.inspect(svg).content_type == "image/svg+xml"
    for bad in (
        b"<svg><script>alert(1)</script></svg>",
        b'<svg onload="x()"></svg>',
        b'<svg><a href="https://evil.test">x</a></svg>',
    ):
        with pytest.raises(logos.LogoError, match="scripts or links"):
            logos.inspect(bad)
    with pytest.raises(logos.LogoError, match="PNG or SVG"):
        logos.inspect(b"GIF89a....")
    with pytest.raises(logos.LogoError, match="1 MB"):
        logos.inspect(b"x" * (logos.MAX_BYTES + 1))


def test_module_catalogue():
    assert modules.tidy(["transport", "fees", "fees"]) == ["fees", "transport"]
    with pytest.raises(ValueError):
        modules.tidy(["spaceships"])
    assert len(modules.CORE) == 18


# --- subject templates --------------------------------------------------------------------------

BASIC = ["KG 1", "KG 2", *[f"Primary {n}" for n in range(1, 7)], "JHS 1", "JHS 2", "JHS 3"]


def _subject(code: str, key: str = "ghana_basic"):
    return next(s for s in templates.SUBJECT_TEMPLATES[key]["subjects"] if s.code == code)


def test_subject_levels_follow_the_curriculum():
    assert templates.subject_levels(_subject("MTH"), BASIC) == BASIC
    assert templates.subject_levels(_subject("SOC"), BASIC)[0] == "Primary 4"
    assert templates.subject_levels(_subject("OWP"), BASIC) == [
        "KG 1",
        "KG 2",
        "Primary 1",
        "Primary 2",
        "Primary 3",
    ]
    assert templates.subject_levels(_subject("CTC"), BASIC) == ["JHS 1", "JHS 2", "JHS 3"]


def test_subject_levels_for_a_school_without_some_levels():
    primary = [f"Primary {n}" for n in range(1, 7)]
    assert templates.subject_levels(_subject("CTC"), primary) == []  # no JHS
    assert templates.subject_levels(_subject("OWP"), primary) == [
        "Primary 1",
        "Primary 2",
        "Primary 3",
    ]  # no KG: starts at the first level
    assert templates.subject_levels(_subject("MTH"), []) == []
    # Primary 5 takes Social Studies even when the school has no "Primary 4"
    assert templates.subject_levels(_subject("SOC"), ["Primary 5", "JHS 1"]) == [
        "Primary 5",
        "JHS 1",
    ]


def test_level_names_on_the_ladder():
    assert templates.level_rank("Primary 4") == templates.level_rank("P4")
    assert templates.level_rank("Basic 4") == templates.level_rank("primary 4")
    assert templates.level_rank("Basic 7") == templates.level_rank("JHS 1")
    assert templates.level_rank("KG 2") < templates.level_rank("Primary 1")
    assert templates.level_rank("Year 7") is None
    assert templates.subject_levels(_subject("CTC"), ["Basic 6", "Basic 7", "Basic 9"]) == [
        "Basic 7",
        "Basic 9",
    ]
    assert templates.subject_levels(_subject("MTH"), ["Year 7"]) == ["Year 7"]
    assert templates.subject_levels(_subject("SOC"), ["Year 7"]) == []


def test_subject_template_codes_are_unique():
    for template in templates.SUBJECT_TEMPLATES.values():
        codes = [s.code for s in template["subjects"]]
        assert len(codes) == len(set(codes))

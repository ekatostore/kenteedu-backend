"""The school API fixtures (a school at northbridge.example.test, members, sign-in), plus a
current year with a few classes."""

from datetime import date

import pytest

from apps.access.tests.conftest import *  # noqa: F403


@pytest.fixture
def year(school):
    from apps.academics.models import AcademicYear

    current = AcademicYear.objects.create(
        name="2026/2027", starts_on=date(2026, 9, 8), ends_on=date(2027, 7, 23), status="current"
    )
    current.terms.create(
        number=1, name="Term 1", starts_on=date(2026, 9, 8), ends_on=date(2026, 12, 18)
    )
    return current


@pytest.fixture
def classes(year):
    """Primary 5A, Primary 5B and JHS 1A, by name."""
    from apps.academics.models import GradeLevel, SchoolClass

    p5 = GradeLevel.objects.create(name="Primary 5", group="primary", position=0)
    jhs1 = GradeLevel.objects.create(name="JHS 1", group="jhs", position=1)
    made = [
        SchoolClass.objects.create(level=p5, section="A", capacity=30),
        SchoolClass.objects.create(level=p5, section="B", capacity=30),
        SchoolClass.objects.create(level=jhs1, section="A", capacity=40),
    ]
    return {c.name: c for c in made}

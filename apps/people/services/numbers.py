"""Admission numbers (NB-2026-0416) and staff IDs (ST-085), from per-school counters."""

from apps.core.models import next_number
from apps.tenancy.context import database_alias


def _prefix() -> str:
    """Two letters from the school's short name ('NBA' → 'NB'), else from its name."""
    from apps.school.models import SchoolProfile

    profile = SchoolProfile.objects.filter(pk=1).only("short_name", "name").first()
    source = (profile.short_name or profile.name) if profile else "SC"
    letters = [c for c in source.upper() if c.isalpha()]
    return "".join(letters[:2]) or "SC"


def next_admission_number(year: int) -> str:
    from ..models import Student

    prefix = _prefix()
    while True:
        number = f"{prefix}-{year}-{next_number('ADM', year=year, using=database_alias()):04d}"
        if not Student.all_objects.filter(admission_number=number).exists():
            return number


def next_staff_id() -> str:
    from ..models import Staff

    while True:
        staff_id = f"ST-{next_number('STF', using=database_alias()):03d}"
        if not Staff.all_objects.filter(staff_id=staff_id).exists():
            return staff_id

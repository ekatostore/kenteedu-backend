"""Who a newsletter goes to.

A school's (kept on Newsletter.audience):
    {"parents": true, "staff": false, "levels": [<level id>], "classes": [<class id>],
     "campus": <campus id> | null}
Parents are the guardians of active students: all of them, or those in the chosen levels
and classes (either list narrows; both together add up), and only one campus's with
Multi-Campus. Staff are the school's staff (one campus's, and those working school-wide).

KenteEdu's (the console):
    {"statuses": ["trial", "active", "read_only"], "plans": ["term"], "schools": [<id>],
     "official_email": false}
Each chosen school's active School Admins and Super Admins (read from its own database),
plus its official email address when asked.

Only people with an email address count; each address gets one copy.
"""

import logging
from dataclasses import dataclass

from django.core.cache import cache

from apps.core.errors import ApiError

logger = logging.getLogger(__name__)
PLATFORM_STATUSES = ("trial", "active", "read_only", "suspended")


@dataclass
class Person:
    email: str
    name: str
    kind: str  # parent, staff, admin
    label: str = ""  # KenteEdu's: the school


def _add(people: dict, email: str, name: str, kind: str, label: str = "") -> None:
    email = (email or "").strip().lower()
    if email and "@" in email:
        people.setdefault(email, Person(email, name, kind, label))


def _ids(raw, key: str) -> list[str]:
    value = raw.get(key) or []
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ApiError("Choose from the lists.", code="invalid", extra={key: ["Choose."]})
    return value[:500]


# --- a school's ----------------------------------------------------------------------------------


def clean_school(raw, account=None, *, sending: bool = False) -> dict:
    from apps.academics.models import GradeLevel, SchoolClass
    from apps.campuses import services as campuses
    from apps.campuses.models import Campus

    raw = raw if isinstance(raw, dict) else {}
    levels = _ids(raw, "levels")
    classes = _ids(raw, "classes")
    found_levels = [
        str(v)
        for v in GradeLevel.objects.filter(public_id__in=levels).values_list("public_id", flat=True)
    ]
    found_classes = [
        str(v)
        for v in SchoolClass.objects.filter(public_id__in=classes).values_list(
            "public_id", flat=True
        )
    ]
    campus = None
    campus_id = raw.get("campus") or None
    if campus_id and campuses.on():
        campus = Campus.objects.filter(public_id=campus_id).first()
        if campus is None:
            raise ApiError("Choose a campus.", code="invalid", extra={"campus": ["Choose."]})
    if account is not None and campuses.on():
        campus = campuses.check_campus(account, campus)
    clean = {
        "parents": bool(raw.get("parents")),
        "staff": bool(raw.get("staff")),
        "levels": found_levels,
        "classes": found_classes,
        "campus": str(campus.public_id) if campus else None,
    }
    if sending and not (clean["parents"] or clean["staff"]):
        raise ApiError(
            "Choose who it goes to: parents, staff or both.",
            code="invalid",
            extra={"audience": ["Choose parents, staff or both."]},
        )
    return clean


def _campus(audience: dict):
    from apps.campuses import services as campuses
    from apps.campuses.models import Campus

    if not audience.get("campus") or not campuses.on():
        return None
    return Campus.objects.filter(public_id=audience["campus"]).first()


def _students(audience: dict):
    from apps.academics.models import SchoolClass
    from apps.communication.services.announcements import _active_students

    campus = _campus(audience)
    levels, picked = audience.get("levels") or [], audience.get("classes") or []
    if not levels and not picked:
        return _active_students(campus=campus)
    classes = list(
        SchoolClass.objects.filter(public_id__in=picked)
        | SchoolClass.objects.filter(level__public_id__in=levels)
    )
    return _active_students(classes, campus=campus)


def school_people(audience: dict) -> list[Person]:
    from apps.communication.services.announcements import _staff
    from apps.people.models import Guardian

    people: dict[str, Person] = {}
    if audience.get("parents"):
        guardians = (
            Guardian.objects.select_related("account__user")
            .filter(child_links__student__in=_students(audience))
            .distinct()
        )
        for guardian in guardians:
            account_email = guardian.account.user.email if guardian.account_id else ""
            _add(people, guardian.email or account_email or "", guardian.full_name, "parent")
    if audience.get("staff"):
        found: dict = {}
        _staff(found, _campus(audience))
        for person in found.values():
            _add(people, person.email, person.name, "staff")
    return list(people.values())


def school_summary(audience: dict) -> list[str]:
    """Tags for the lists: "Parents · JHS 1, JHS 2A", "Staff", "Kasoa"."""
    from apps.academics.models import GradeLevel, SchoolClass

    tags = []
    if audience.get("parents"):
        names = list(
            GradeLevel.objects.filter(public_id__in=audience.get("levels") or []).values_list(
                "name", flat=True
            )
        ) + [
            c.name
            for c in SchoolClass.objects.select_related("level").filter(
                public_id__in=audience.get("classes") or []
            )
        ]
        if names:
            more = "…" if len(names) > 4 else ""
            tags.append("Parents · " + ", ".join(names[:4]) + more)
        else:
            tags.append("All parents")
    if audience.get("staff"):
        tags.append("Staff")
    campus = _campus(audience)
    if campus is not None:
        tags.append(campus.name)
    return tags


# --- KenteEdu's ----------------------------------------------------------------------------------


def clean_platform(raw, *, sending: bool = False) -> dict:
    from apps.tenancy.models import Plan, School

    raw = raw if isinstance(raw, dict) else {}
    statuses = [s for s in _ids(raw, "statuses") if s in PLATFORM_STATUSES]
    plans = list(Plan.objects.filter(code__in=_ids(raw, "plans")).values_list("code", flat=True))
    schools = [
        str(v)
        for v in School.objects.filter(public_id__in=_ids(raw, "schools")).values_list(
            "public_id", flat=True
        )
    ]
    clean = {
        "statuses": statuses if (statuses or schools) else ["trial", "active", "read_only"],
        "plans": plans,
        "schools": schools,
        "official_email": bool(raw.get("official_email")),
    }
    if sending and not platform_schools(clean).exists():
        raise ApiError(
            "No school matches who it goes to.",
            code="invalid",
            extra={"audience": ["No school matches."]},
        )
    return clean


def platform_schools(audience: dict):
    from apps.tenancy import statuses
    from apps.tenancy.models import School

    schools = School.objects.filter(database_status=statuses.DB_HEALTHY)
    if audience.get("schools"):
        return schools.filter(public_id__in=audience["schools"])
    schools = schools.filter(status__in=audience.get("statuses") or ["trial", "active"])
    if audience.get("plans"):
        schools = schools.filter(subscription__plan__code__in=audience["plans"])
    return schools.order_by("name")


def _admins_of(school) -> list[tuple[str, str]]:
    """(email, name) of a school's active School Admins and Super Admins. Cached a while,
    since the console's estimate asks for every school."""
    key = f"newsletters:admins:{school.pk}"
    found = cache.get(key)
    if found is not None:
        return found
    from apps.access.models import SchoolAccount
    from apps.tenancy.scope import school_scope

    try:
        with school_scope(school.pk):
            found = [
                (account.user.email or "", account.user.full_name)
                for account in SchoolAccount.objects.select_related("user").filter(
                    status=SchoolAccount.Status.ACTIVE,
                    role__key__in=("school_admin", "super_admin"),
                )
            ]
    except Exception:  # one school's database being away mustn't stop the rest
        logger.exception("Couldn’t read the admins of school %s", school.pk)
        return []
    cache.set(key, found, 600)
    return found


def platform_people(audience: dict) -> list[Person]:
    people: dict[str, Person] = {}
    for school in platform_schools(audience):
        for email, name in _admins_of(school):
            _add(people, email, name, "admin", school.name)
        if audience.get("official_email"):
            _add(people, school.official_email, school.name, "admin", school.name)
    return list(people.values())


def platform_summary(audience: dict) -> list[str]:
    from apps.tenancy import statuses

    if audience.get("schools"):
        count = len(audience["schools"])
        return [f"{count} chosen school{'s' if count != 1 else ''}"]
    tags = [statuses.label(s) for s in audience.get("statuses") or []]
    from apps.tenancy.models import Plan

    labels = dict(Plan.objects.values_list("code", "label"))
    tags += [labels.get(code, code) for code in audience.get("plans") or []]
    return tags

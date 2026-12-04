"""Names for school databases and their connections. Pure Python.

Database names go into SQL (CREATE DATABASE), so they're built from an already-validated
subdomain and checked again against a strict pattern before use.
"""

import re

from .hosts import is_school_slug

_DB_NAME = re.compile(r"^tenant_[a-z0-9_]{2,50}$")


class InvalidName(ValueError):
    pass


def database_name_for(slug: str) -> str:
    """'tema-hills' → 'tenant_tema_hills'."""
    if not is_school_slug(slug):
        raise InvalidName(f"{slug!r} isn't a valid school address.")
    return check_database_name(f"tenant_{slug.replace('-', '_')}")


def check_database_name(name: str) -> str:
    if not _DB_NAME.match(name):
        raise InvalidName(f"{name!r} isn't a valid school database name.")
    return name


def connection_alias(school_id: int) -> str:
    """The Django connection alias for a school's database."""
    return f"school_{int(school_id)}"


def tenant_code(number: int) -> str:
    """7 → 'tn_0007' (screen 06's "Tenant ID")."""
    return f"tn_{number:04d}"


def restored_name(slug: str, number: int) -> str:
    """The database a restore makes: 'tenant_tema_hills_r3' (a school's 3rd restore)."""
    if not 1 <= number <= 9999:
        raise InvalidName("Restore number out of range.")
    return check_database_name(f"{database_name_for(slug)}_r{number}")

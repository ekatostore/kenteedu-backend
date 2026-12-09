import re

from .hosts import is_school_slug

_DB_NAME = re.compile(r"^tenant_[a-z0-9_]{2,50}$")


class InvalidName(ValueError):
    pass


def database_name_for(slug: str) -> str:
    if not is_school_slug(slug):
        raise InvalidName(f"{slug!r} isn't a valid school address.")
    return check_database_name(f"tenant_{slug.replace('-', '_')}")


def check_database_name(name: str) -> str:
    if not _DB_NAME.match(name):
        raise InvalidName(f"{name!r} isn't a valid school database name.")
    return name


def connection_alias(school_id: int) -> str:
    return f"school_{int(school_id)}"


def tenant_code(number: int) -> str:
    return f"tn_{number:04d}"


def restored_name(slug: str, number: int) -> str:
    if not 1 <= number <= 9999:
        raise InvalidName("Restore number out of range.")
    return check_database_name(f"{database_name_for(slug)}_r{number}")

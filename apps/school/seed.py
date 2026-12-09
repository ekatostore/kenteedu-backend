from collections.abc import Callable
from dataclasses import dataclass

from .models import SchoolProfile


@dataclass(frozen=True)
class Seeder:
    key: str
    label: str
    run: Callable


def seed_profile(school, alias: str) -> str:
    _, created = SchoolProfile.objects.using(alias).update_or_create(
        pk=1,
        defaults={
            "name": school.name,
            "school_type": school.school_type,
            "region": school.region,
            "city": school.city,
            "email": school.official_email,
            "phone": school.phone,
            "platform_school_id": school.public_id,
        },
    )
    return "school profile created" if created else "school profile updated"


def seed_roles(school, alias: str) -> str:
    from apps.access.models import Role

    created = Role.ensure_defaults()
    return f"{created} default roles created" if created else "default roles already there"


SEEDERS: list[Seeder] = [
    Seeder("profile", "School profile", seed_profile),
    Seeder("roles", "Roles & permissions", seed_roles),
]

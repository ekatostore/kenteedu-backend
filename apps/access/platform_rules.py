"""Rules KenteEdu sets for every school (the console's Settings → Security), read from the
platform database and cached for a minute.

- "2-step for school admins" (G4): on, School Admins and Super Admins need two-step
  verification at every school, whatever the school's role says. Off, each school decides
  with the role's "Require two-step verification" switch (Roles & permissions).
"""

from django.core.cache import cache

from apps.tenancy.context import use_platform_database

TWO_STEP_KEY = "platform-rules:two-step-admins"
ADMIN_ROLES = frozenset({"super_admin", "school_admin"})


def admins_need_two_step() -> bool:
    found = cache.get(TWO_STEP_KEY)
    if found is None:
        from apps.console.models import PlatformSettings

        try:
            with use_platform_database():
                found = PlatformSettings.load().require_two_step_for_school_admins
        except Exception:  # can't read it: the safe answer, not cached
            return True
        cache.set(TWO_STEP_KEY, found, 60)
    return bool(found)


def two_step_forced(role) -> bool:
    """KenteEdu requires two-step for this role at every school."""
    return role.key in ADMIN_ROLES and admins_need_two_step()


def forget() -> None:
    """After the console changes the setting: schools follow within a request."""
    cache.delete(TWO_STEP_KEY)

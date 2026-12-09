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
        except Exception:
            return True
        cache.set(TWO_STEP_KEY, found, 60)
    return bool(found)


def two_step_forced(role) -> bool:
    return role.key in ADMIN_ROLES and admins_need_two_step()


def forget() -> None:
    cache.delete(TWO_STEP_KEY)

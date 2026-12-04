"""Platform staff roles and what each may do. Pure Python, reviewed in pull requests.

Permissions are plain strings checked by the API. Some belong to later phases (schools,
databases, billing, support sign-in); they're listed now so the table is complete.
"""

from dataclasses import dataclass

# --- permissions -------------------------------------------------------------------------
OVERVIEW_VIEW = "overview.view"
ONBOARDING_VIEW = "onboarding.view"
ONBOARDING_MANAGE = "onboarding.manage"
ONBOARDING_EXPORT = "onboarding.export"
TEAM_VIEW = "team.view"
TEAM_MANAGE = "team.manage"
AUDIT_VIEW = "audit.view"
AUDIT_EXPORT = "audit.export"
AUDIT_VIEW_IP = "audit.view_ip"
SETTINGS_VIEW = "settings.view"
SETTINGS_MANAGE = "settings.manage"
# Later phases
SCHOOLS_VIEW = "schools.view"
SCHOOLS_MANAGE = "schools.manage"
DATABASES_MANAGE = "databases.manage"
BILLING_VIEW = "billing.view"
BILLING_MANAGE = "billing.manage"
SUPPORT_SIGN_IN = "support.sign_in"
SCHOOL_ADMINS_RESET = "schools.reset_admin_password"  # send a school admin a reset link
NEWSLETTERS_VIEW = "newsletters.view"
NEWSLETTERS_MANAGE = "newsletters.manage"  # write, test, schedule and send

ALL_PERMISSIONS: frozenset[str] = frozenset(
    {
        OVERVIEW_VIEW,
        ONBOARDING_VIEW,
        ONBOARDING_MANAGE,
        ONBOARDING_EXPORT,
        TEAM_VIEW,
        TEAM_MANAGE,
        AUDIT_VIEW,
        AUDIT_EXPORT,
        AUDIT_VIEW_IP,
        SETTINGS_VIEW,
        SETTINGS_MANAGE,
        SCHOOLS_VIEW,
        SCHOOLS_MANAGE,
        DATABASES_MANAGE,
        BILLING_VIEW,
        BILLING_MANAGE,
        SUPPORT_SIGN_IN,
        SCHOOL_ADMINS_RESET,
        NEWSLETTERS_VIEW,
        NEWSLETTERS_MANAGE,
    }
)

# --- roles -------------------------------------------------------------------------------
SUPER_ADMIN = "super_admin"
DEVELOPER = "developer"
SUPPORT = "support"
BILLING = "billing"


@dataclass(frozen=True)
class RoleInfo:
    label: str
    summary: str  # "Can do" on Team & access
    permissions: frozenset[str]


ROLES: dict[str, RoleInfo] = {
    SUPER_ADMIN: RoleInfo("Platform Super Admin", "All", ALL_PERMISSIONS),
    DEVELOPER: RoleInfo(
        "Developer",
        "Create schools, databases, migrations",
        frozenset(
            {
                OVERVIEW_VIEW,
                ONBOARDING_VIEW,
                ONBOARDING_MANAGE,
                ONBOARDING_EXPORT,
                TEAM_VIEW,
                AUDIT_VIEW,
                SETTINGS_VIEW,
                SCHOOLS_VIEW,
                SCHOOLS_MANAGE,
                DATABASES_MANAGE,
            }
        ),
    ),
    SUPPORT: RoleInfo(
        "Support",
        "View schools, sign in as support (logged), reset admin passwords, newsletters",
        frozenset(
            {
                OVERVIEW_VIEW,
                ONBOARDING_VIEW,
                ONBOARDING_MANAGE,
                ONBOARDING_EXPORT,
                TEAM_VIEW,
                SCHOOLS_VIEW,
                SUPPORT_SIGN_IN,
                SCHOOL_ADMINS_RESET,
                NEWSLETTERS_VIEW,
                NEWSLETTERS_MANAGE,
            }
        ),
    ),
    BILLING: RoleInfo(
        "Billing",
        "Plans, invoices, payments",
        frozenset(
            {
                OVERVIEW_VIEW,
                ONBOARDING_VIEW,
                TEAM_VIEW,
                BILLING_VIEW,
                BILLING_MANAGE,
                NEWSLETTERS_VIEW,
            }
        ),
    ),
}

ROLE_CHOICES = [(key, info.label) for key, info in ROLES.items()]


def role_label(role: str) -> str:
    info = ROLES.get(role)
    return info.label if info else role


def permissions_for(role: str) -> frozenset[str]:
    info = ROLES.get(role)
    return info.permissions if info else frozenset()


def has_permission(role: str, permission: str) -> bool:
    return permission in permissions_for(role)


def roles_with(permission: str) -> list[str]:
    return [key for key, info in ROLES.items() if permission in info.permissions]

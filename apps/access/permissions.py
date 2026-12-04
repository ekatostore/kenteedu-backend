"""What a role can do in a school (Settings → Roles & permissions, screen 04). Pure Python.

A role's permissions are a map of module → actions, e.g. {"students": ["view", "export"]}.
Optional modules (fees, library, transport...) only count while the school has them
turned on; their permissions are kept while a module is off and work again when it's back.

Later phases check permissions with apps.access.authentication.SchoolPermission
(`permission_required = ("students", "view")`).
"""

from dataclasses import dataclass

VIEW, CREATE, EDIT, DELETE, EXPORT = "view", "create", "edit", "delete", "export"
ACTIONS = (VIEW, CREATE, EDIT, DELETE, EXPORT)
ACTION_LABELS = {VIEW: "View", CREATE: "Create", EDIT: "Edit", DELETE: "Delete", EXPORT: "Export"}


@dataclass(frozen=True)
class Module:
    key: str
    label: str
    group: str
    optional: str | None = None  # the optional module id (apps.onboarding.options) or None
    actions: tuple[str, ...] = ACTIONS


MODULES: tuple[Module, ...] = (
    Module("students", "Students", "Academics"),
    Module("staff", "Staff", "Academics"),
    Module("guardians", "Guardians", "Academics"),
    Module("classes", "Classes", "Academics"),
    Module("subjects", "Subjects", "Academics"),
    Module("timetable", "Timetable", "Academics"),
    Module("attendance", "Attendance", "Academics"),
    Module("exams", "Exams & grading", "Academics"),
    Module("report_cards", "Report cards", "Academics"),
    Module("lesson_notes", "Lesson notes", "Academics", actions=(VIEW, CREATE, EDIT, DELETE)),
    Module("announcements", "Announcements", "Communication"),
    Module("messages", "Messages", "Communication", "messaging"),
    Module("newsletters", "Newsletters", "Communication", actions=(VIEW, CREATE, EDIT, DELETE)),
    Module("fees", "Fees & payments", "Operations", "fees"),
    Module("library", "Library", "Operations", "library"),
    Module("transport", "Transport", "Operations", "transport"),
    Module("hostel", "Hostel", "Operations", "hostel"),
    Module("inventory", "Inventory", "Operations", "inventory"),
    Module("health", "Health records", "Operations", "health"),
    Module("discipline", "Discipline", "Operations", "discipline"),
    Module("documents", "Documents", "Operations", "documents"),
    Module("academic_setup", "Academic setup", "Administration", actions=(VIEW, EDIT)),
    Module("users", "Users", "Administration"),
    Module("roles", "Roles & permissions", "Administration", actions=(VIEW, CREATE, EDIT, DELETE)),
    Module("settings", "Settings", "Administration", actions=(VIEW, EDIT)),
    Module("audit_log", "Audit log", "Administration", actions=(VIEW, EXPORT)),
)
BY_KEY = {module.key: module for module in MODULES}

# Modules added after schools were already running. Each school's default roles are offered
# them once (Role.ensure_defaults, run by migrate_schools): a role that doesn't have the
# module yet gets the default grant; a School Admin who later takes it away keeps it away.
ADDED_LATER = ("lesson_notes", "discipline", "hostel", "inventory", "documents", "newsletters")
ADMIN_MODULES = frozenset({"users", "roles", "settings", "audit_log"})

# Which records a role sees in each module (enforced by later phases' queries).
DATA_SCOPES = {
    "all": "Whole school",
    "own_classes": "Own classes and subjects only",
    "own_children": "Own children only",
    "self": "Own record only",
}

# "staff" counts towards the 2-step figure on Settings → Users; parents and students don't.
KINDS = ("staff", "parent", "student")


class InvalidPermissions(ValueError):
    """Permissions that don't fit the catalogue (unknown module or action)."""


def full() -> dict[str, list[str]]:
    return {module.key: list(module.actions) for module in MODULES}


def normalise(raw: dict | None) -> dict[str, list[str]]:
    """Check and tidy a permission map: known modules and actions only, actions in order,
    modules with no actions dropped. Raises InvalidPermissions with a sentence."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise InvalidPermissions("Permissions must be a map of module to actions.")
    clean: dict[str, list[str]] = {}
    for key, actions in raw.items():
        module = BY_KEY.get(key)
        if module is None:
            raise InvalidPermissions(f"“{key}” isn’t a module.")
        if not isinstance(actions, list | tuple):
            raise InvalidPermissions(f"Give the actions for {module.label} as a list.")
        wrong = [a for a in actions if a not in module.actions]
        if wrong:
            allowed = ", ".join(module.actions)
            raise InvalidPermissions(f"{module.label} allows only: {allowed}.")
        chosen = [a for a in module.actions if a in set(actions)]
        if chosen and VIEW not in chosen:
            chosen.insert(0, VIEW)  # you can't edit or export what you can't see
        if chosen:
            clean[key] = chosen
    return clean


def module_enabled(key: str, enabled_optional: frozenset[str] | set[str]) -> bool:
    module = BY_KEY.get(key)
    return module is not None and (module.optional is None or module.optional in enabled_optional)


def effective(permissions: dict, enabled_optional: frozenset[str] | set[str]) -> dict:
    """The permissions that apply now: those of turned-off modules are left out."""
    return {
        key: list(actions)
        for key, actions in permissions.items()
        if module_enabled(key, enabled_optional)
    }


def allows(
    permissions: dict, module: str, action: str, enabled_optional: frozenset[str] | set[str]
) -> bool:
    return module_enabled(module, enabled_optional) and action in permissions.get(module, ())


def combine(base: dict, extra: dict | None, removed: dict | None) -> dict:
    """A role's permissions plus a person's extras, minus what was taken away. View goes
    with the last other action of a module only if it was removed explicitly."""
    result = {key: list(actions) for key, actions in base.items()}
    for key, actions in (extra or {}).items():
        module = BY_KEY.get(key)
        if module is None:
            continue
        merged = set(result.get(key, [])) | set(actions)
        result[key] = [a for a in module.actions if a in merged]
    for key, actions in (removed or {}).items():
        if key in result:
            result[key] = [a for a in result[key] if a not in set(actions)]
            if not result[key] or (VIEW in actions):
                result.pop(key)
    return result


def _grant(**modules: str) -> dict[str, list[str]]:
    """_grant(students="view export") → {"students": ["view", "export"]}"""
    return normalise({key: actions.split() for key, actions in modules.items()})


@dataclass(frozen=True)
class DefaultRole:
    key: str
    name: str
    description: str
    permissions: dict
    data_scope: str = "all"
    kind: str = "staff"
    module: str | None = None  # shown as a badge (screen 04): the optional module it's for
    is_system: bool = False  # can't be edited or deleted
    is_protected: bool = False  # can't be deleted; keeps the Administration permissions
    requires_two_step: bool = False


DEFAULT_ROLES: tuple[DefaultRole, ...] = (
    DefaultRole(
        "super_admin",
        "Super Admin",
        "Everything, including other Super Admins. Can't be changed.",
        full(),
        is_system=True,
        requires_two_step=True,
    ),
    DefaultRole(
        "school_admin",
        "School Admin",
        "Runs the school: people, academics, settings, users and roles.",
        full(),
        is_protected=True,
        requires_two_step=True,
    ),
    DefaultRole(
        "teacher",
        "Teacher",
        "Their classes: attendance, grading, report cards.",
        _grant(
            students="view export",
            guardians="view",
            classes="view",
            subjects="view",
            attendance="view create edit export",
            exams="view create edit export",
            report_cards="view edit export",
            lesson_notes="view create edit delete",
            timetable="view",
            announcements="view create",
            library="view",
            discipline="view create edit",
            health="view",
            hostel="view",  # housemasters are teachers: their hostel is set on the hostel
            inventory="view create",  # ask the store for items
            documents="view",
            messages="view create",
        ),
        data_scope="own_classes",
    ),
    DefaultRole(
        "accountant",
        "Accountant",
        "Fees, payments and receipts.",
        _grant(
            fees="view create edit delete export",
            students="view export",
            guardians="view",
            classes="view",
            announcements="view",
            inventory="view create",
            documents="view",
        ),
        module="fees",
    ),
    DefaultRole(
        "librarian",
        "Librarian",
        "Books, loans and returns.",
        _grant(
            library="view create edit delete export",
            students="view",
            staff="view",
            classes="view",
            announcements="view",
            inventory="view create",
            documents="view",
        ),
        module="library",
    ),
    DefaultRole(
        "school_nurse",
        "School Nurse",
        "Health records and sick-bay visits.",
        _grant(
            health="view create edit export",
            students="view",
            guardians="view",
            classes="view",
            announcements="view",
            inventory="view create",
            documents="view",
        ),
        module="health",
    ),
    DefaultRole(
        "house_staff",
        "House Staff",
        "Their hostel: boarders, exeats and the roll call.",
        _grant(
            hostel="view create edit",
            students="view",
            guardians="view",
            classes="view",
            announcements="view",
            inventory="view create",
            documents="view",
        ),
        data_scope="own_classes",
        module="hostel",
    ),
    DefaultRole(
        "storekeeper",
        "Storekeeper",
        "Stock, staff requests to the store and the asset register.",
        _grant(
            inventory="view create edit delete export",
            documents="view",
            students="view",
            staff="view",
            classes="view",
            announcements="view",
        ),
        module="inventory",
    ),
    DefaultRole(
        "driver",
        "Driver",
        "Their routes and the pupils on them.",
        _grant(transport="view", students="view", announcements="view", documents="view"),
        module="transport",
    ),
    DefaultRole(
        "parent",
        "Parent",
        "Their children's attendance, results, fees and announcements.",
        _grant(
            students="view",
            attendance="view",
            exams="view",
            report_cards="view",
            timetable="view",
            announcements="view",
            fees="view",
            transport="view",
            hostel="view",
            library="view",
            health="view",
            discipline="view",
            documents="view create",
            messages="view create",
        ),
        data_scope="own_children",
        kind="parent",
    ),
    DefaultRole(
        "student",
        "Student",
        "Their own timetable, results and announcements.",
        _grant(
            students="view",
            attendance="view",
            exams="view",
            report_cards="view",
            timetable="view",
            announcements="view",
            library="view",
            hostel="view",
            documents="view",
        ),
        data_scope="self",
        kind="student",
    ),
)
DEFAULT_ROLE_KEYS = frozenset(role.key for role in DEFAULT_ROLES)
ADMIN_ROLE_KEYS = frozenset({"super_admin", "school_admin"})
# KenteEdu's support staff while a School Admin allows it (apps.support): view only, hidden.
SUPPORT_ROLE = "kenteedu_support"

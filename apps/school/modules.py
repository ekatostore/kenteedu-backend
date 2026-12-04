"""What each module is called and does (wizard step 3, Settings → Modules). Pure Python.

The ids match apps.onboarding.options.OPTIONAL_MODULES and apps.access.permissions.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class OptionalModule:
    id: str
    label: str
    badge: str  # the two-letter tile
    description: str
    adds: str  # "Adds Library menu, Librarian role and overdue widget."
    roles: tuple[str, ...] = ()  # role keys that only make sense with it


OPTIONAL: tuple[OptionalModule, ...] = (
    OptionalModule(
        "library",
        "Library",
        "Lb",
        "Catalogue books, issue and return, track overdue items and fines.",
        "Adds Library menu, Librarian role and overdue widget.",
        ("librarian",),
    ),
    OptionalModule(
        "fees",
        "Fees & Payments",
        "GH₵",
        "Fee structures, invoices, mobile money & bank payments, receipts.",
        "Adds Fees menu, Accountant role, fee widgets and reminders.",
        ("accountant",),
    ),
    OptionalModule(
        "transport",
        "Transport",
        "Tr",
        "Bus routes, vehicles, drivers, pick-up points and riders.",
        "Adds Transport menu and bus fee item.",
        ("driver",),
    ),
    OptionalModule(
        "hostel",
        "Hostel / Boarding",
        "Ho",
        "Houses, rooms, bed allocation and boarding attendance.",
        "Adds Hostel menu and House Master role.",
    ),
    OptionalModule(
        "inventory",
        "Inventory & Assets",
        "In",
        "Furniture, devices, stock levels and asset assignments.",
        "Adds Inventory menu and stock alerts.",
    ),
    OptionalModule(
        "discipline",
        "Disciplinary Records",
        "Ds",
        "Log incidents, actions taken and notify guardians.",
        "Adds Discipline tab on student profiles.",
    ),
    OptionalModule(
        "health",
        "Medical / Health",
        "Md",
        "Allergies, conditions, clinic visits and emergency contacts.",
        "Adds Health tab, School Nurse role and alerts.",
        ("school_nurse",),
    ),
    OptionalModule(
        "documents",
        "Document Management",
        "Dc",
        "Birth certificates, transcripts and other uploads per person.",
        "Adds Documents menu and upload steps in forms.",
    ),
    OptionalModule(
        "messaging",
        "Messaging & Chat",
        "Ch",
        "Private messages between staff, parents and students.",
        "Adds Messages menu and chat on parent app.",
    ),
    OptionalModule(
        "multi-campus",
        "Multi-Campus",
        "Mc",
        "Run several campuses or branches from one account.",
        "Adds campus switcher and combined reports.",
    ),
)
OPTIONAL_IDS = frozenset(m.id for m in OPTIONAL)
BY_ID = {m.id: m for m in OPTIONAL}

CORE: tuple[str, ...] = (
    "Users & roles",
    "School profile",
    "Academic years & terms",
    "Departments",
    "Grade levels",
    "Classes & sections",
    "Students",
    "Teachers & staff",
    "Parents & guardians",
    "Subjects",
    "Subject assignment",
    "Enrollment",
    "Attendance",
    "Exams & grading",
    "Report cards",
    "Timetable",
    "Announcements",
    "Notifications",
)


def tidy(ids) -> list[str]:
    """Known ids only, in catalogue order. Raises ValueError for an unknown one."""
    wanted = set(ids)
    unknown = wanted - OPTIONAL_IDS
    if unknown:
        raise ValueError(f"Unknown module: {', '.join(sorted(unknown))}.")
    return [m.id for m in OPTIONAL if m.id in wanted]

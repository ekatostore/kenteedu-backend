"""Things people can be notified about, and how by default (screen 13). Pure Python."""

from dataclasses import dataclass

ONBOARDING = "onboarding"
BILLING = "billing"
DATABASES = "databases"

CATEGORIES = {ONBOARDING: "Onboarding", BILLING: "Billing", DATABASES: "Databases"}


@dataclass(frozen=True)
class Channels:
    in_app: bool
    email: bool
    sms: bool


@dataclass(frozen=True)
class EventInfo:
    label: str
    category: str
    defaults: Channels
    # Staff whose role has this permission receive the event.
    audience_permission: str


NEW_ONBOARDING_REQUEST = "onboarding.new_request"
PAYMENT_RECEIVED = "billing.payment_received"
INVOICE_OVERDUE = "billing.invoice_overdue"
JOB_FAILED = "databases.job_failed"
TRIAL_ENDING = "billing.trial_ending"

EVENTS: dict[str, EventInfo] = {
    NEW_ONBOARDING_REQUEST: EventInfo(
        "New onboarding request", ONBOARDING, Channels(True, True, False), "onboarding.manage"
    ),
    PAYMENT_RECEIVED: EventInfo(
        "Payment received", BILLING, Channels(True, False, False), "billing.view"
    ),
    INVOICE_OVERDUE: EventInfo(
        "Invoice overdue", BILLING, Channels(True, True, False), "billing.view"
    ),
    JOB_FAILED: EventInfo(
        "Migration or backup failed", DATABASES, Channels(True, True, True), "databases.manage"
    ),
    TRIAL_ENDING: EventInfo("Trial ending", BILLING, Channels(True, False, False), "billing.view"),
}


# --- School notifications (Phase 9, screen 07/03) ---------------------------------------------
# Kept apart from the platform's EVENTS so the console's settings screen doesn't list them.

ATTENDANCE = "attendance"
FEES = "fees"
ACADEMICS = "academics"
COMMUNICATION = "communication"
SYSTEM = "system"

SCHOOL_CATEGORIES = {
    ATTENDANCE: "Attendance",
    FEES: "Fees",
    ACADEMICS: "Academics",
    COMMUNICATION: "Communication",
    SYSTEM: "System",
}


@dataclass(frozen=True)
class SchoolEventInfo:
    label: str
    category: str
    defaults: Channels
    audiences: frozenset  # role kinds who can get it: "staff", "parent", "student"
    module: str | None = None  # an optional module it belongs to (hidden while off)
    # Channels the sender decides (an announcement's SMS); the person can't turn them off.
    locked: frozenset = frozenset()


STUDENT_ABSENT = "attendance.student_absent"
PAYMENT_RECEIVED_SCHOOL = "fees.payment_received"
DISCOUNT_APPROVAL = "fees.discount_approval"
RESULTS_SUBMITTED = "academics.results_submitted"
RESULTS_REVIEWED = "academics.results_reviewed"
INVIGILATION = "academics.invigilation"
DISCIPLINE_SHARED = "students.discipline_shared"
CLINIC_VISIT_SHARED = "students.clinic_visit"
BUS_BOARDING = "students.bus_boarding"
HOSTEL_EXEAT = "students.hostel_exeat"
HOSTEL_LATE = "system.hostel_late"
HOSTEL_ROLL_ABSENT = "system.hostel_roll_absent"
INVENTORY_REQUEST = "system.inventory_request"
INVENTORY_REQUEST_DONE = "system.inventory_request_done"
INVENTORY_LOW_STOCK = "system.inventory_low_stock"
REPORT_CARD_READY = "academics.report_card_ready"
NEW_ANNOUNCEMENT = "communication.announcement"
NEW_MESSAGE = "communication.message"
MESSAGE_REPORTED = "communication.message_reported"
DOCUMENT_UPLOADED = "system.document_uploaded"
DOCUMENT_REVIEWED = "students.document_reviewed"
DOCUMENT_EXPIRING = "system.document_expiring"
LIBRARY_OVERDUE = "system.library_overdue"
STAFF_JOINED = "system.staff_joined"
PAYMENT_ACCOUNT_CHANGED = "system.payment_account_changed"
LESSON_NOTE_SUBMITTED = "academics.lesson_note_submitted"
LESSON_NOTE_REVIEWED = "academics.lesson_note_reviewed"
LESSON_NOTES_DUE = "academics.lesson_notes_due"
SUPPORT_REQUEST = "system.support_request"
SUPPORT_VISIT = "system.support_visit"

_PARENTS = frozenset({"parent"})
_STAFF = frozenset({"staff"})
_EVERYONE = frozenset({"staff", "parent", "student"})

SCHOOL_EVENTS: dict[str, SchoolEventInfo] = {
    STUDENT_ABSENT: SchoolEventInfo(
        "Student absent", ATTENDANCE, Channels(True, False, True), _PARENTS
    ),
    PAYMENT_RECEIVED_SCHOOL: SchoolEventInfo(
        "Payment received",
        FEES,
        # SMS on: parents expect a text receipt. Staff alerts carry no SMS text, so staff
        # aren't texted for each payment.
        Channels(True, True, True),
        frozenset({"staff", "parent"}),
        module="fees",
    ),
    # To School Admins when the fees office adds or changes a discount; to its maker once
    # it's approved.
    DISCOUNT_APPROVAL: SchoolEventInfo(
        "Discounts waiting for approval", FEES, Channels(True, False, False), _STAFF, module="fees"
    ),
    RESULTS_SUBMITTED: SchoolEventInfo(
        "Results submitted for approval", ACADEMICS, Channels(True, False, False), _STAFF
    ),
    # To the teacher who submitted: sent back (with the note) or approved.
    RESULTS_REVIEWED: SchoolEventInfo(
        "Results approved or sent back", ACADEMICS, Channels(True, False, False), _STAFF
    ),
    # To invigilators: the papers they invigilate when a timetable is published or a paper
    # of theirs changes, and on the morning of each exam day.
    INVIGILATION: SchoolEventInfo(
        "Exam invigilation", ACADEMICS, Channels(True, True, False), _STAFF
    ),
    # To guardians when the school shares a behaviour record (SMS offered for a suspension
    # or exclusion) or a sick-bay visit (SMS offered when sent home or referred).
    DISCIPLINE_SHARED: SchoolEventInfo(
        "Behaviour record", ACADEMICS, Channels(True, True, True), _PARENTS, module="discipline"
    ),
    # To guardians when the bus register is submitted: boarded (morning, afternoon) or
    # didn't board the bus home (SMS offered).
    BUS_BOARDING: SchoolEventInfo(
        "School bus", ACADEMICS, Channels(True, False, True), _PARENTS, module="transport"
    ),
    # Granted (in the app), left and back (SMS offered), late back (SMS offered).
    HOSTEL_EXEAT: SchoolEventInfo(
        "Exeats", ACADEMICS, Channels(True, False, True), _PARENTS, module="hostel"
    ),
    HOSTEL_LATE: SchoolEventInfo(
        "Late back from exeat", SYSTEM, Channels(True, False, False), _STAFF, module="hostel"
    ),
    HOSTEL_ROLL_ABSENT: SchoolEventInfo(
        "Absent at roll call", SYSTEM, Channels(True, False, False), _STAFF, module="hostel"
    ),
    # To the storekeeper: a new request, an item down to its reorder level.
    INVENTORY_REQUEST: SchoolEventInfo(
        "Store requests", SYSTEM, Channels(True, False, False), _STAFF, module="inventory"
    ),
    INVENTORY_LOW_STOCK: SchoolEventInfo(
        "Low stock", SYSTEM, Channels(True, True, False), _STAFF, module="inventory"
    ),
    # To the member of staff who asked: issued or declined.
    INVENTORY_REQUEST_DONE: SchoolEventInfo(
        "Your store requests", SYSTEM, Channels(True, False, False), _STAFF, module="inventory"
    ),
    CLINIC_VISIT_SHARED: SchoolEventInfo(
        "Sick bay visit", ACADEMICS, Channels(True, True, True), _PARENTS, module="health"
    ),
    REPORT_CARD_READY: SchoolEventInfo(
        "Grades published", ACADEMICS, Channels(True, True, True), frozenset({"parent", "student"})
    ),
    LESSON_NOTE_SUBMITTED: SchoolEventInfo(
        "Lesson note to review", ACADEMICS, Channels(True, False, False), _STAFF
    ),
    LESSON_NOTE_REVIEWED: SchoolEventInfo(
        "Lesson note approved or sent back", ACADEMICS, Channels(True, False, False), _STAFF
    ),
    # On the due day, for subjects with no note yet for next week. Email on: it's weekly.
    LESSON_NOTES_DUE: SchoolEventInfo(
        "Lesson notes due", ACADEMICS, Channels(True, True, False), _STAFF
    ),
    NEW_ANNOUNCEMENT: SchoolEventInfo(
        "New announcement",
        COMMUNICATION,
        Channels(True, False, False),
        _EVERYONE,
        locked=frozenset({"sms", "email"}),
    ),
    NEW_MESSAGE: SchoolEventInfo(
        "New message", COMMUNICATION, Channels(True, False, False), _EVERYONE, module="messaging"
    ),
    # To staff who review chat (Messages → Reports, C1): someone reported a message.
    MESSAGE_REPORTED: SchoolEventInfo(
        "Reported messages", COMMUNICATION, Channels(True, True, False), _STAFF, module="messaging"
    ),
    # To the office: a parent uploaded a document for review.
    DOCUMENT_UPLOADED: SchoolEventInfo(
        "Document uploaded", SYSTEM, Channels(True, False, False), _STAFF, module="documents"
    ),
    # To the parent who uploaded it: accepted or not.
    DOCUMENT_REVIEWED: SchoolEventInfo(
        "Documents you uploaded",
        ACADEMICS,
        Channels(True, True, False),
        _PARENTS,
        module="documents",
    ),
    # 30 days before and on the day a document expires.
    DOCUMENT_EXPIRING: SchoolEventInfo(
        "Documents expiring", SYSTEM, Channels(True, True, False), _STAFF, module="documents"
    ),
    # To the borrower (a member of staff, or the student and their family) the day after a
    # library book is due, then weekly.
    LIBRARY_OVERDUE: SchoolEventInfo(
        "Library overdue", SYSTEM, Channels(True, False, True), _EVERYONE, module="library"
    ),
    STAFF_JOINED: SchoolEventInfo("New staff joined", SYSTEM, Channels(True, False, False), _STAFF),
    # Where parents' online payments settle changed (Settings → Integrations): worth an email.
    PAYMENT_ACCOUNT_CHANGED: SchoolEventInfo(
        "Online payment account changed",
        SYSTEM,
        Channels(True, False, True),
        _STAFF,
        module="fees",
    ),
    # KenteEdu support asks to look, and signs in (apps.support): School Admins.
    SUPPORT_REQUEST: SchoolEventInfo(
        "KenteEdu support asks to view the school", SYSTEM, Channels(True, True, False), _STAFF
    ),
    SUPPORT_VISIT: SchoolEventInfo(
        "KenteEdu support signed in", SYSTEM, Channels(True, False, False), _STAFF
    ),
}

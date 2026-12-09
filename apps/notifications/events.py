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
    audience_permission: str


NEW_ONBOARDING_REQUEST = "onboarding.new_request"
PAYMENT_RECEIVED = "billing.payment_received"
INVOICE_OVERDUE = "billing.invoice_overdue"
JOB_FAILED = "databases.job_failed"
TRIAL_ENDING = "billing.trial_ending"
SENDER_ID_REQUEST = "onboarding.sender_id"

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
    SENDER_ID_REQUEST: EventInfo(
        "SMS sender ID requests", ONBOARDING, Channels(True, False, False), "schools.manage"
    ),
}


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
    audiences: frozenset
    module: str | None = None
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
SENDER_ID_CHANGED = "system.sender_id"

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
        Channels(True, True, True),
        frozenset({"staff", "parent"}),
        module="fees",
    ),
    DISCOUNT_APPROVAL: SchoolEventInfo(
        "Discounts waiting for approval", FEES, Channels(True, False, False), _STAFF, module="fees"
    ),
    RESULTS_SUBMITTED: SchoolEventInfo(
        "Results submitted for approval", ACADEMICS, Channels(True, False, False), _STAFF
    ),
    RESULTS_REVIEWED: SchoolEventInfo(
        "Results approved or sent back", ACADEMICS, Channels(True, False, False), _STAFF
    ),
    INVIGILATION: SchoolEventInfo(
        "Exam invigilation", ACADEMICS, Channels(True, True, False), _STAFF
    ),
    DISCIPLINE_SHARED: SchoolEventInfo(
        "Behaviour record", ACADEMICS, Channels(True, True, True), _PARENTS, module="discipline"
    ),
    BUS_BOARDING: SchoolEventInfo(
        "School bus", ACADEMICS, Channels(True, False, True), _PARENTS, module="transport"
    ),
    HOSTEL_EXEAT: SchoolEventInfo(
        "Exeats", ACADEMICS, Channels(True, False, True), _PARENTS, module="hostel"
    ),
    HOSTEL_LATE: SchoolEventInfo(
        "Late back from exeat", SYSTEM, Channels(True, False, False), _STAFF, module="hostel"
    ),
    HOSTEL_ROLL_ABSENT: SchoolEventInfo(
        "Absent at roll call", SYSTEM, Channels(True, False, False), _STAFF, module="hostel"
    ),
    INVENTORY_REQUEST: SchoolEventInfo(
        "Store requests", SYSTEM, Channels(True, False, False), _STAFF, module="inventory"
    ),
    INVENTORY_LOW_STOCK: SchoolEventInfo(
        "Low stock", SYSTEM, Channels(True, True, False), _STAFF, module="inventory"
    ),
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
    MESSAGE_REPORTED: SchoolEventInfo(
        "Reported messages", COMMUNICATION, Channels(True, True, False), _STAFF, module="messaging"
    ),
    DOCUMENT_UPLOADED: SchoolEventInfo(
        "Document uploaded", SYSTEM, Channels(True, False, False), _STAFF, module="documents"
    ),
    DOCUMENT_REVIEWED: SchoolEventInfo(
        "Documents you uploaded",
        ACADEMICS,
        Channels(True, True, False),
        _PARENTS,
        module="documents",
    ),
    DOCUMENT_EXPIRING: SchoolEventInfo(
        "Documents expiring", SYSTEM, Channels(True, True, False), _STAFF, module="documents"
    ),
    LIBRARY_OVERDUE: SchoolEventInfo(
        "Library overdue", SYSTEM, Channels(True, False, True), _EVERYONE, module="library"
    ),
    STAFF_JOINED: SchoolEventInfo("New staff joined", SYSTEM, Channels(True, False, False), _STAFF),
    SENDER_ID_CHANGED: SchoolEventInfo(
        "SMS sender ID", SYSTEM, Channels(True, True, False), _STAFF
    ),
    PAYMENT_ACCOUNT_CHANGED: SchoolEventInfo(
        "Online payment account changed",
        SYSTEM,
        Channels(True, False, True),
        _STAFF,
        module="fees",
    ),
    SUPPORT_REQUEST: SchoolEventInfo(
        "KenteEdu support asks to view the school", SYSTEM, Channels(True, True, False), _STAFF
    ),
    SUPPORT_VISIT: SchoolEventInfo(
        "KenteEdu support signed in", SYSTEM, Channels(True, False, False), _STAFF
    ),
}

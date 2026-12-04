"""School lifecycle rules. Pure Python."""

DRAFT = "draft"
PROVISIONING = "provisioning"
FAILED = "failed"
TRIAL = "trial"
ACTIVE = "active"
READ_ONLY = "read_only"
SUSPENDED = "suspended"
ARCHIVED = "archived"

LABELS = {
    DRAFT: "Draft",
    PROVISIONING: "Setting up",
    FAILED: "Setup failed",
    TRIAL: "Trial",
    ACTIVE: "Active",
    READ_ONLY: "Read-only",
    SUSPENDED: "Suspended",
    ARCHIVED: "Archived",
}
CHOICES = list(LABELS.items())

# People can sign in and use the school.
SERVABLE = frozenset({TRIAL, ACTIVE, READ_ONLY})
# Only reading is allowed.
READ_ONLY_STATES = frozenset({READ_ONLY})
# Background jobs that change data or send SMS/email (announcements, scheduled reports,
# late fees) only run for these: a read-only school's sending is paused (09/09).
WRITABLE = frozenset({TRIAL, ACTIVE})
# Can be suspended / reactivated.
SUSPENDABLE = frozenset({TRIAL, ACTIVE, READ_ONLY})

# Database health (screen 09)
DB_PENDING = "pending"
DB_HEALTHY = "healthy"
DB_MIGRATING = "migrating"
DB_MIGRATION_FAILED = "migration_failed"
DB_ARCHIVED = "archived"
DB_RESTORING = "restoring"  # a backup is being restored: the school answers 503 meanwhile
DB_LABELS = {
    DB_PENDING: "Not created",
    DB_HEALTHY: "Healthy",
    DB_MIGRATING: "Migrating",
    DB_MIGRATION_FAILED: "Migration failed",
    DB_ARCHIVED: "Archived",
    DB_RESTORING: "Restoring",
}
DB_CHOICES = list(DB_LABELS.items())


def label(status: str) -> str:
    return LABELS.get(status, status)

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

SERVABLE = frozenset({TRIAL, ACTIVE, READ_ONLY})
READ_ONLY_STATES = frozenset({READ_ONLY})
WRITABLE = frozenset({TRIAL, ACTIVE})
SUSPENDABLE = frozenset({TRIAL, ACTIVE, READ_ONLY})

DB_PENDING = "pending"
DB_HEALTHY = "healthy"
DB_MIGRATING = "migrating"
DB_MIGRATION_FAILED = "migration_failed"
DB_ARCHIVED = "archived"
DB_RESTORING = "restoring"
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

import uuid

from django.conf import settings
from django.core.cache import cache
from django.db import models
from django.utils import timezone

from apps.core.models import BaseModel, TimeStampedModel, next_number

from . import pricing, statuses
from .naming import connection_alias

SCHOOL_CACHE_PREFIX = "tenancy:school:v2:"


class DatabaseServer(TimeStampedModel):
    name = models.SlugField(max_length=40, unique=True)
    label = models.CharField(max_length=80)
    region = models.CharField(max_length=40, blank=True)
    url_env = models.CharField(
        max_length=60, default="DATABASE_URL", help_text="Environment variable with its URL."
    )
    accepting_new_schools = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.label or self.name

    @classmethod
    def default(cls) -> "DatabaseServer":
        server, _ = cls.objects.get_or_create(
            name="primary",
            defaults={"label": "Primary", "region": settings.DEFAULT_DATABASE_REGION},
        )
        return server


class Plan(TimeStampedModel):
    code = models.SlugField(max_length=20, unique=True)
    label = models.CharField(max_length=60)
    price_per_student = models.DecimalField(max_digits=10, decimal_places=2, help_text="GH₵")
    per = models.CharField(
        max_length=10, choices=[("term", "Every term"), ("year", "Every academic year")]
    )
    grace_days = models.PositiveSmallIntegerField()
    minimum_charge = models.DecimalField(
        max_digits=12, decimal_places=2, default=0, help_text="GH₵, per invoice"
    )
    free_sms_credits = models.PositiveIntegerField(default=0, help_text="Per billing period")
    includes_optional_modules = models.BooleanField(default=True)
    is_active = models.BooleanField(default=True)
    available_for_new = models.BooleanField(default=True)

    class Meta:
        ordering = ["price_per_student"]

    def __str__(self) -> str:
        return self.label

    @classmethod
    def ensure_defaults(cls) -> None:
        for terms in pricing.DEFAULT_PLANS:
            cls.objects.get_or_create(
                code=terms.code,
                defaults={
                    "label": terms.label,
                    "price_per_student": terms.price_per_student,
                    "per": terms.per,
                    "grace_days": terms.grace_days,
                    **pricing.DEFAULT_PLAN_EXTRAS.get(terms.code, {}),
                },
            )

    @property
    def terms(self) -> pricing.PlanTerms:
        return pricing.PlanTerms(
            self.code, self.label, self.price_per_student, self.per, self.grace_days
        )


class School(BaseModel):
    tenant_number = models.PositiveIntegerField(unique=True, editable=False)
    name = models.CharField(max_length=150)
    slug = models.CharField("subdomain", max_length=40, unique=True)
    school_type = models.CharField(max_length=20, blank=True)
    region = models.CharField(max_length=30, blank=True)
    city = models.CharField(max_length=80, blank=True)
    official_email = models.EmailField()
    phone = models.CharField(max_length=16, help_text="E.164, e.g. +233302123456")
    status = models.CharField(
        max_length=20, choices=statuses.CHOICES, default=statuses.DRAFT, db_index=True
    )
    allowed_modules = models.JSONField(default=list, blank=True)
    seed_defaults = models.BooleanField(default=True)
    onboarding_request = models.ForeignKey(
        "onboarding.OnboardingRequest",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="schools",
    )

    admin_name = models.CharField(max_length=150)
    admin_email = models.EmailField()
    admin_phone = models.CharField(max_length=16, blank=True)
    send_invitation = models.BooleanField(default=True)

    database_name = models.CharField(max_length=63, unique=True)
    database_server = models.ForeignKey(DatabaseServer, on_delete=models.PROTECT)
    database_status = models.CharField(
        max_length=20, choices=statuses.DB_CHOICES, default=statuses.DB_PENDING
    )
    schema_version = models.CharField(max_length=40, blank=True)
    schema_fingerprint = models.CharField(max_length=64, blank=True)
    migrated_at = models.DateTimeField(null=True, blank=True)

    suspended_at = models.DateTimeField(null=True, blank=True)
    suspended_until = models.DateField(null=True, blank=True)
    suspension_reason = models.CharField(max_length=30, blank=True)
    suspension_message = models.CharField(max_length=300, blank=True)
    status_before_suspension = models.CharField(max_length=20, blank=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+"
    )
    went_live_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["name"]
        indexes = [models.Index(fields=["status", "name"])]

    def __str__(self) -> str:
        return self.name

    @property
    def tenant_code(self) -> str:
        from .naming import tenant_code

        return tenant_code(self.tenant_number)

    @property
    def alias(self) -> str:
        return connection_alias(self.pk)

    @property
    def address(self) -> str:
        return f"{self.slug}.{settings.TENANT_ROOT_DOMAIN}"

    @property
    def is_servable(self) -> bool:
        return (
            self.status in statuses.SERVABLE
            and self.database_status == statuses.DB_HEALTHY
            and not self.is_deleted
        )

    def save(self, *args, **kwargs):
        if self.tenant_number is None:
            self.tenant_number = next_number("TN")
        super().save(*args, **kwargs)
        cache.delete(f"{SCHOOL_CACHE_PREFIX}{self.slug}")


class Subscription(TimeStampedModel):
    class Status(models.TextChoices):
        TRIAL = "trial", "Trial"
        ACTIVE = "active", "Active"
        READ_ONLY = "read_only", "Read-only"
        LOCKED = "locked", "Locked"
        CANCELLED = "cancelled", "Cancelled"

    school = models.OneToOneField(School, on_delete=models.CASCADE, related_name="subscription")
    plan = models.ForeignKey(Plan, on_delete=models.PROTECT)
    status = models.CharField(max_length=20, choices=Status.choices)
    estimated_students = models.PositiveIntegerField(default=0)
    discount = models.CharField(
        max_length=20,
        choices=[(key, label) for key, (label, _) in pricing.DISCOUNTS.items()],
        default="none",
    )
    starts_on = models.DateField(default=timezone.localdate)
    trial_ends_on = models.DateField(null=True, blank=True)
    period_starts_on = models.DateField(null=True, blank=True)
    renews_on = models.DateField(null=True, blank=True)
    next_plan = models.ForeignKey(
        Plan, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    students_billed = models.PositiveIntegerField(default=0)
    held = models.CharField(
        max_length=10, blank=True, choices=[("read_only", "Read-only"), ("lock", "Locked")]
    )

    def __str__(self) -> str:
        return f"{self.school} · {self.plan}"

    @property
    def renewal_plan(self) -> Plan:
        return self.next_plan or self.plan


class ProvisioningRun(TimeStampedModel):
    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        RUNNING = "running", "Running"
        SUCCEEDED = "succeeded", "Done"
        FAILED = "failed", "Failed"

    school = models.ForeignKey(School, on_delete=models.CASCADE, related_name="provisioning_runs")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.QUEUED)
    steps = models.JSONField(default=list)
    log = models.TextField(blank=True)
    error = models.TextField(blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    started_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"Provisioning {self.school} ({self.status})"


class MigrationRollout(TimeStampedModel):
    class Status(models.TextChoices):
        RUNNING = "running", "Running"
        FINISHED = "finished", "Finished"

    release = models.CharField(max_length=40)
    fingerprint = models.CharField(max_length=64)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.RUNNING)
    started_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    started_by_label = models.CharField(max_length=60, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"Rollout {self.release}"


class MigrationResult(TimeStampedModel):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        SUCCEEDED = "succeeded", "Succeeded"
        FAILED = "failed", "Failed"
        SKIPPED = "skipped", "Up to date"

    rollout = models.ForeignKey(MigrationRollout, on_delete=models.CASCADE, related_name="results")
    school = models.ForeignKey(School, on_delete=models.CASCADE, related_name="migration_results")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    from_version = models.CharField(max_length=40, blank=True)
    error = models.TextField(blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["rollout", "school"], name="one_result_per_school")
        ]


class SenderId(TimeStampedModel):
    class Status(models.TextChoices):
        PENDING = "pending", "Waiting for approval"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Not approved"
        WITHDRAWN = "withdrawn", "Withdrawn"
        REPLACED = "replaced", "Replaced"

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    school = models.ForeignKey(School, on_delete=models.CASCADE, related_name="sender_ids")
    name = models.CharField(max_length=11)
    key = models.CharField(max_length=11, db_index=True)
    purpose = models.CharField(max_length=300, blank=True)
    status = models.CharField(
        max_length=12, choices=Status.choices, default=Status.PENDING, db_index=True
    )
    requested_by_name = models.CharField(max_length=150, blank=True)
    requested_by_email = models.EmailField(blank=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    decision_note = models.CharField(max_length=300, blank=True)
    paused_at = models.DateTimeField(null=True, blank=True)
    pause_reason = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["school"],
                condition=models.Q(status="pending"),
                name="one_pending_sender_id_per_school",
            ),
            models.UniqueConstraint(
                fields=["school"],
                condition=models.Q(status="approved"),
                name="one_approved_sender_id_per_school",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.get_status_display()}) for {self.school}"

    @property
    def in_use(self) -> bool:
        return self.status == self.Status.APPROVED and self.paused_at is None

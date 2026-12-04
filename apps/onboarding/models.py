"""Requests to join from the website ("Request to join" form).

The platform team works through them in the console (Phase 2):
New → Contacted → Demo booked → Approved → School created, or Declined.
"""

from django.conf import settings
from django.db import models

from apps.core.ghana import REGIONS, format_ghana_phone
from apps.core.models import BaseModel

from . import options, stages


class OnboardingRequest(BaseModel):
    class Status(models.TextChoices):
        NEW = stages.NEW, "New"
        CONTACTED = stages.CONTACTED, "Contacted"
        DEMO_BOOKED = stages.DEMO_BOOKED, "Demo booked"
        APPROVED = stages.APPROVED, "Approved"
        SCHOOL_CREATED = stages.SCHOOL_CREATED, "School created"
        DECLINED = stages.DECLINED, "Declined"

    reference = models.CharField(max_length=20, unique=True, editable=False)
    # The pipeline stage (the console calls it "stage"). Change it with services.pipeline.
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.NEW, db_index=True
    )
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        help_text="The team member looking after this request.",
    )
    contacted_at = models.DateTimeField(null=True, blank=True)
    demo_booked_at = models.DateTimeField(null=True, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    school_created_at = models.DateTimeField(null=True, blank=True)
    declined_at = models.DateTimeField(null=True, blank=True)
    decline_reason = models.TextField(max_length=1000, blank=True)

    # 1. About the school
    school_name = models.CharField(max_length=120)
    school_type = models.CharField(max_length=20, choices=options.SCHOOL_TYPES)
    region = models.CharField(max_length=20, choices=[(region, region) for region in REGIONS])
    city = models.CharField(max_length=80)
    student_band = models.CharField(max_length=20, choices=options.STUDENT_BANDS)
    campuses = models.CharField(max_length=10, choices=options.CAMPUS_COUNTS)
    website = models.URLField(max_length=220, blank=True)

    # 2. Contact person
    contact_name = models.CharField(max_length=100)
    contact_role = models.CharField(max_length=20, choices=options.CONTACT_ROLES)
    contact_phone = models.CharField(max_length=16, help_text="E.164, e.g. +233248135520")
    contact_email = models.EmailField(db_index=True)
    whatsapp_ok = models.BooleanField(default=False)

    # 3. What they need
    plan = models.CharField(max_length=10, choices=options.PLAN_CHOICES)
    optional_modules = models.JSONField(default=list, blank=True)
    current_system = models.CharField(max_length=20, choices=options.CURRENT_SYSTEMS, blank=True)
    start_term = models.CharField(max_length=20, choices=options.START_TERMS, blank=True)

    # 4. Call or demo
    contact_method = models.CharField(max_length=10, choices=options.CONTACT_METHODS)
    preferred_date = models.DateField(null=True, blank=True)
    preferred_time = models.CharField(max_length=10, choices=options.CALL_TIMES)
    notes = models.TextField(max_length=1000, blank=True)

    # Consent and where the request came from
    consent_at = models.DateTimeField()
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["status", "created_at"]),
            models.Index(fields=["owner", "status"]),
        ]

    def __str__(self) -> str:
        return f"{self.reference} · {self.school_name}"

    @property
    def contact_phone_display(self) -> str:
        return format_ghana_phone(self.contact_phone)

    @property
    def optional_module_labels(self) -> list[str]:
        return [options.label(options.OPTIONAL_MODULES, value) for value in self.optional_modules]


class OnboardingNote(BaseModel):
    """An internal note on a request ("Notes" on screen 12). Only staff see these."""

    request = models.ForeignKey(
        OnboardingRequest, on_delete=models.CASCADE, related_name="internal_notes"
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+"
    )
    body = models.TextField(max_length=2000)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"Note on {self.request.reference}"


class Demo(BaseModel):
    """A call, online demo or school visit booked with the school (screen 16)."""

    class Method(models.TextChoices):
        PHONE = "phone", "Phone call"
        ONLINE = "online", "Online (Google Meet)"
        VISIT = "visit", "School visit"

    class Status(models.TextChoices):
        SCHEDULED = "scheduled", "Scheduled"
        CANCELLED = "cancelled", "Cancelled"
        COMPLETED = "completed", "Completed"

    request = models.ForeignKey(OnboardingRequest, on_delete=models.CASCADE, related_name="demos")
    method = models.CharField(max_length=10, choices=Method.choices)
    starts_at = models.DateTimeField()
    duration_minutes = models.PositiveSmallIntegerField()
    host = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="hosted_demos"
    )
    meeting_link = models.URLField(max_length=300, blank=True)
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.SCHEDULED, db_index=True
    )
    school_notified = models.BooleanField(default=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+"
    )
    cancelled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["starts_at"]
        indexes = [models.Index(fields=["host", "status", "starts_at"])]

    def __str__(self) -> str:
        return f"{self.get_method_display()} with {self.request.school_name} at {self.starts_at}"

    @property
    def ends_at(self):
        from datetime import timedelta

        return self.starts_at + timedelta(minutes=self.duration_minutes)

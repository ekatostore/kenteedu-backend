from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.core.models import BaseModel, TimeStampedModel

INVITATION_HOURS = 72


class SchoolProfile(TimeStampedModel):
    class Ownership(models.TextChoices):
        PRIVATE = "private", "Private"
        PUBLIC = "public", "Public"
        MISSION = "mission", "Mission / faith-based"
        COMMUNITY = "community", "Community"
        INTERNATIONAL = "international", "International"

    name = models.CharField(max_length=150)
    short_name = models.CharField(max_length=40, blank=True)
    motto = models.CharField(max_length=150, blank=True)
    school_type = models.CharField(max_length=20, blank=True)
    ownership = models.CharField(max_length=15, choices=Ownership.choices, blank=True)
    year_founded = models.PositiveSmallIntegerField(null=True, blank=True)

    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=16, blank=True)
    website = models.URLField(blank=True)
    region = models.CharField(max_length=30, blank=True)
    city = models.CharField(max_length=80, blank=True)
    digital_address = models.CharField(max_length=20, blank=True)
    street_address = models.CharField(max_length=250, blank=True)

    primary_colour = models.CharField(max_length=7, default="#123B2A")
    accent_colour = models.CharField(max_length=7, default="#E3A72F")
    report_footer = models.CharField(max_length=150, blank=True)

    time_zone = models.CharField(max_length=40, default="Africa/Accra")
    date_format = models.CharField(max_length=20, default="d_mmm_yyyy")

    platform_school_id = models.UUIDField()

    def __str__(self) -> str:
        return self.name

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)


class SchoolLogo(TimeStampedModel):
    content = models.BinaryField()
    content_type = models.CharField(max_length=30)
    width = models.PositiveIntegerField(null=True, blank=True)
    height = models.PositiveIntegerField(null=True, blank=True)
    sha256 = models.CharField(max_length=64)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)


class SetupProgress(TimeStampedModel):
    STEPS = ("profile", "academic_year", "modules", "classes", "team", "review")

    completed_steps = models.JSONField(default=list, blank=True)
    team = models.JSONField(default=list, blank=True)
    launched_at = models.DateTimeField(null=True, blank=True)
    launched_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def load(cls) -> "SetupProgress":
        progress, _ = cls.objects.get_or_create(pk=1)
        return progress

    @property
    def launched(self) -> bool:
        return self.launched_at is not None


def default_invitation_expiry():
    return timezone.now() + timedelta(hours=INVITATION_HOURS)


class SchoolInvitation(BaseModel):
    email = models.EmailField(blank=True)
    full_name = models.CharField(max_length=150)
    phone = models.CharField(max_length=16, blank=True)
    role = models.CharField(max_length=40, default="school_admin")
    account = models.ForeignKey(
        "access.SchoolAccount",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="invitations",
    )
    channels = models.JSONField(default=list, blank=True)
    invited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    token_hash = models.CharField(max_length=64, unique=True)
    expires_at = models.DateTimeField(default=default_invitation_expiry)
    accepted_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"Invitation for {self.email or self.phone}"

    def is_usable(self, now=None) -> bool:
        now = now or timezone.now()
        return self.accepted_at is None and self.revoked_at is None and self.expires_at > now

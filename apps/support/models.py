from django.conf import settings
from django.db import models

from apps.core.models import BaseModel


class SupportSession(BaseModel):
    class Status(models.TextChoices):
        REQUESTED = "requested", "Waiting for the school"
        APPROVED = "approved", "Approved"
        ACTIVE = "active", "Signed in"
        DECLINED = "declined", "Declined"
        ENDED = "ended", "Ended"
        EXPIRED = "expired", "Expired"

    school = models.ForeignKey(
        "tenancy.School", on_delete=models.CASCADE, related_name="support_sessions"
    )
    staff = models.ForeignKey(
        "console.StaffAccount", on_delete=models.PROTECT, related_name="support_sessions"
    )
    reason = models.CharField(max_length=300)
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.REQUESTED, db_index=True
    )
    request_expires_at = models.DateTimeField()
    approved_at = models.DateTimeField(null=True, blank=True)
    approved_by_name = models.CharField(max_length=150, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    ended_by_name = models.CharField(max_length=150, blank=True)
    decline_note = models.CharField(max_length=300, blank=True)
    school_account_id = models.PositiveIntegerField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["school", "status"])]

    def __str__(self) -> str:
        return f"{self.staff} → {self.school} ({self.status})"

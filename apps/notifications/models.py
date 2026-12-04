"""In-app notifications and each person's choice of channels (screen 13).

A shared app: the platform database holds staff notifications; from Phase 4 each school
database holds its own users' notifications.
"""

import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.core.models import TimeStampedModel

from .events import CATEGORIES, EVENTS, SCHOOL_CATEGORIES, SCHOOL_EVENTS

EVENT_CHOICES = [(key, info.label) for key, info in (EVENTS | SCHOOL_EVENTS).items()]
CATEGORY_CHOICES = list((CATEGORIES | SCHOOL_CATEGORIES).items())


class Notification(TimeStampedModel):
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications"
    )
    event = models.CharField(max_length=50, choices=EVENT_CHOICES)
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES)
    title = models.CharField(max_length=200)
    body = models.CharField(max_length=500, blank=True)
    # Where "View request" goes in the console, e.g. "/onboarding/requests/<uuid>".
    link = models.CharField(max_length=300, blank=True)
    action_label = models.CharField(max_length=40, blank=True)
    target_type = models.CharField(max_length=100, blank=True)
    target_id = models.CharField(max_length=64, blank=True)
    # The same event about the same thing reaches each person once.
    dedupe_key = models.CharField(max_length=200, blank=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["recipient", "read_at", "-created_at"])]
        constraints = [
            models.UniqueConstraint(
                fields=["recipient", "dedupe_key"],
                condition=~Q(dedupe_key=""),
                name="unique_notification_per_recipient",
            )
        ]

    def __str__(self) -> str:
        return f"{self.title} → {self.recipient}"


class NotificationPreference(models.Model):
    """Only stored when someone changes a default."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notification_preferences"
    )
    event = models.CharField(max_length=50, choices=EVENT_CHOICES)
    in_app = models.BooleanField(default=True)
    email = models.BooleanField(default=True)
    sms = models.BooleanField(default=False)
    # Phone notifications (school app, P1). Empty: follows in_app, so rows saved before push
    # existed keep doing what in-app does.
    push = models.BooleanField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "event"], name="unique_preference_per_event")
        ]

    def __str__(self) -> str:
        return f"{self.user} · {self.event}"

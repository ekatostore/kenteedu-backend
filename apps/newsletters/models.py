"""Newsletters, in both kinds of database (SHARED_APP_LABELS):

- in a school's database: the school's newsletters to its parents and staff;
- in the platform database: KenteEdu's newsletters to school admins (the console).

The same tables serve both, so the builder, sending, unsubscribing and the stats are one
piece of code. Unsubscribes are per database: leaving one school's newsletter doesn't touch
another school's, nor KenteEdu's.
"""

import uuid

from django.conf import settings
from django.db import models

from apps.core.models import BaseModel, TimeStampedModel


class Newsletter(BaseModel):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        SCHEDULED = "scheduled", "Scheduled"
        SENDING = "sending", "Sending"
        SENT = "sent", "Sent"

    title = models.CharField(max_length=150)  # the sender's own name for it
    subject = models.CharField(max_length=150, blank=True)
    preheader = models.CharField(max_length=150, blank=True)  # the inbox's preview line
    blocks = models.JSONField(default=list)  # see blocks.py
    audience = models.JSONField(default=dict)  # see audience.py
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.DRAFT, db_index=True
    )
    scheduled_for = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    recipient_count = models.PositiveIntegerField(default=0)  # set when sending starts
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    sent_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return self.title


class NewsletterRecipient(TimeStampedModel):
    """One person a newsletter went to, and what happened to it (Resend's webhooks)."""

    class Status(models.TextChoices):
        QUEUED = "queued", "Waiting"
        SKIPPED = "skipped", "Not sent (unsubscribed)"
        SENT = "sent", "Sent"
        DELIVERED = "delivered", "Delivered"
        BOUNCED = "bounced", "Bounced"
        COMPLAINED = "complained", "Marked as spam"
        FAILED = "failed", "Failed"

    newsletter = models.ForeignKey(Newsletter, on_delete=models.CASCADE, related_name="recipients")
    email = models.EmailField()
    name = models.CharField(max_length=150, blank=True)
    kind = models.CharField(max_length=10)  # parent, staff, admin
    label = models.CharField(max_length=150, blank=True)  # KenteEdu's: the school's name
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.QUEUED, db_index=True
    )
    message_id = models.CharField(max_length=100, blank=True, db_index=True)  # Resend's id
    error = models.CharField(max_length=300, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    opened_at = models.DateTimeField(null=True, blank=True)  # first open
    clicked_at = models.DateTimeField(null=True, blank=True)  # first click
    opens = models.PositiveIntegerField(default=0)
    clicks = models.PositiveIntegerField(default=0)
    unsubscribed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.UniqueConstraint(fields=["newsletter", "email"], name="newsletter_email_once")
        ]


class NewsletterLink(models.Model):
    """Clicks per link in a newsletter (the report's "Top links")."""

    newsletter = models.ForeignKey(Newsletter, on_delete=models.CASCADE, related_name="links")
    url = models.TextField()
    url_hash = models.CharField(max_length=64)
    clicks = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-clicks"]
        constraints = [
            models.UniqueConstraint(fields=["newsletter", "url_hash"], name="newsletter_link_once")
        ]

    def __str__(self) -> str:
        return self.url


class Unsubscribe(TimeStampedModel):
    """Addresses that don't get newsletters from this sender any more."""

    class Reason(models.TextChoices):
        UNSUBSCRIBED = "unsubscribed", "Unsubscribed"
        COMPLAINED = "complained", "Marked as spam"
        BOUNCED = "bounced", "Address doesn’t work"

    email = models.EmailField(unique=True)  # lower case
    name = models.CharField(max_length=150, blank=True)
    reason = models.CharField(max_length=15, choices=Reason.choices)
    newsletter = models.ForeignKey(
        Newsletter, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["-created_at"]


class NewsletterImage(TimeStampedModel):
    """A picture in an image block, in the documents storage. Served publicly (emails load
    it), so the address carries a random id."""

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    key = models.CharField(max_length=200)
    content_type = models.CharField(max_length=20)
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()
    size = models.PositiveIntegerField()
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

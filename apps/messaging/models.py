from django.db import models

from apps.core.models import TimeStampedModel


class MessageLog(TimeStampedModel):
    class Channel(models.TextChoices):
        SMS = "sms", "SMS"
        EMAIL = "email", "Email"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed"

    channel = models.CharField(max_length=10, choices=Channel.choices)
    purpose = models.CharField(max_length=80, db_index=True)
    idempotency_key = models.CharField(max_length=200, unique=True)
    recipients = models.JSONField(default=list)
    subject = models.CharField(max_length=250, blank=True)
    body = models.TextField(blank=True)
    sms_parts = models.PositiveSmallIntegerField(null=True, blank=True)
    provider = models.CharField(max_length=40, blank=True)
    sender = models.CharField(max_length=11, blank=True)
    provider_message_ids = models.JSONField(default=list, blank=True)
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.PENDING, db_index=True
    )
    attempts = models.PositiveSmallIntegerField(default=0)
    last_error = models.TextField(blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.get_channel_display()} {self.purpose} → {', '.join(self.recipients)}"

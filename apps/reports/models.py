import uuid

from django.db import models

from apps.core.models import TimeStampedModel


class ScheduledReport(TimeStampedModel):
    class Frequency(models.TextChoices):
        WEEKLY = "weekly", "Weekly"
        MONTHLY = "monthly", "Monthly"

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    report = models.CharField(max_length=40)
    params = models.JSONField(default=dict, blank=True)
    frequency = models.CharField(max_length=8, choices=Frequency.choices)
    weekday = models.PositiveSmallIntegerField(default=0)
    day_of_month = models.PositiveSmallIntegerField(default=1)
    recipients = models.JSONField(default=list)
    active = models.BooleanField(default=True)
    owner = models.ForeignKey(
        "access.SchoolAccount", on_delete=models.CASCADE, related_name="scheduled_reports"
    )
    last_sent_on = models.DateField(null=True, blank=True)
    last_error = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["report", "created_at"]

    def __str__(self) -> str:
        return f"{self.report} · {self.get_frequency_display()}"

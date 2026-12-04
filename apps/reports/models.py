"""Scheduled reports (screen 04/06 "Scheduled reports"): a report emailed weekly or
monthly as a CSV attachment. Each run checks again that whoever set it up may still see it."""

import uuid

from django.db import models

from apps.core.models import TimeStampedModel


class ScheduledReport(TimeStampedModel):
    class Frequency(models.TextChoices):
        WEEKLY = "weekly", "Weekly"
        MONTHLY = "monthly", "Monthly"

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    report = models.CharField(max_length=40)  # a key of apps.reports.registry.REPORTS
    params = models.JSONField(default=dict, blank=True)  # class, period; the term is "current"
    frequency = models.CharField(max_length=8, choices=Frequency.choices)
    weekday = models.PositiveSmallIntegerField(default=0)  # 0 = Monday (weekly)
    day_of_month = models.PositiveSmallIntegerField(default=1)  # 1–28 (monthly)
    recipients = models.JSONField(default=list)  # email addresses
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

"""Discipline records, in each school's own database (the optional Discipline module).

An incident is one student's: what happened (its type, when, where), who reported it, the
action taken and whether it's resolved. Recording the same incident for several students
makes one record each, sharing a `batch`. Parents see a record only once it's shared with
them; a suspension or exclusion is always shared and their family told (SMS too).
"""

from django.db import models

from apps.core.models import BaseModel


class IncidentType(BaseModel):
    class Severity(models.TextChoices):
        MINOR = "minor", "Minor"
        SERIOUS = "serious", "Serious"

    name = models.CharField(max_length=80)
    severity = models.CharField(max_length=7, choices=Severity.choices, default=Severity.MINOR)
    position = models.PositiveSmallIntegerField(default=100)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["position", "name"]

    def __str__(self) -> str:
        return self.name


class Incident(BaseModel):
    class Action(models.TextChoices):
        NONE = "none", "No action yet"
        WARNING = "warning", "Warning"
        COUNSELLING = "counselling", "Counselling"
        DETENTION = "detention", "Detention"
        WORK_DUTY = "work_duty", "Work duty"
        PARENTS_CALLED = "parents_called", "Parents called in"
        SUSPENSION = "suspension", "Suspension"
        EXCLUSION = "exclusion", "Exclusion (asked to leave the school)"

    class Status(models.TextChoices):
        OPEN = "open", "Open"
        RESOLVED = "resolved", "Resolved"

    student = models.ForeignKey(
        "people.Student", on_delete=models.CASCADE, related_name="incidents"
    )
    term = models.ForeignKey(
        "academics.Term", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    incident_type = models.ForeignKey(IncidentType, on_delete=models.PROTECT, related_name="+")
    occurred_on = models.DateField()
    occurred_at = models.TimeField(null=True, blank=True)
    location = models.CharField(max_length=120, blank=True)
    description = models.TextField()
    reported_by = models.ForeignKey(
        "access.SchoolAccount", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    action = models.CharField(max_length=14, choices=Action.choices, default=Action.NONE)
    action_notes = models.TextField(blank=True)
    suspended_from = models.DateField(null=True, blank=True)
    suspended_until = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.OPEN)
    follow_up = models.TextField(blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    shared_with_parents = models.BooleanField(default=False)
    parents_told_at = models.DateTimeField(null=True, blank=True)
    batch = models.UUIDField(null=True, blank=True, db_index=True)

    class Meta:
        ordering = ["-occurred_on", "-created_at"]
        indexes = [models.Index(fields=["student", "occurred_on"])]

    def __str__(self) -> str:
        return f"{self.incident_type} · {self.occurred_on:%d %b %Y}"

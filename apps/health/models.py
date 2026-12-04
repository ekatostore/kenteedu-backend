"""Sick-bay (clinic) visits, in each school's own database (the optional Health module).

A student's health details (blood group, allergies, conditions, doctor) stay on
people.StudentHealth. Medical text is encrypted at rest. Parents see a visit once it's
shared with them; a student sent home or referred is always shared, and the family told.
"""

from django.db import models

from apps.core.fields import EncryptedTextField
from apps.core.models import BaseModel


class ClinicVisit(BaseModel):
    class Outcome(models.TextChoices):
        BACK_TO_CLASS = "back_to_class", "Back to class"
        RESTED = "rested", "Rested in the sick bay"
        SENT_HOME = "sent_home", "Sent home"
        REFERRED = "referred", "Referred to a hospital or clinic"

    student = models.ForeignKey(
        "people.Student", on_delete=models.CASCADE, related_name="clinic_visits"
    )
    visited_at = models.DateTimeField()
    complaint = EncryptedTextField()
    temperature = models.DecimalField(max_digits=4, decimal_places=1, null=True, blank=True)
    treatment = EncryptedTextField(blank=True, default="")
    medication = EncryptedTextField(blank=True, default="")
    outcome = models.CharField(
        max_length=14, choices=Outcome.choices, default=Outcome.BACK_TO_CLASS
    )
    referred_to = models.CharField(max_length=120, blank=True)
    guardian_contacted = models.BooleanField(default=False)
    notes = EncryptedTextField(blank=True, default="")
    recorded_by = models.ForeignKey(
        "access.SchoolAccount", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    shared_with_parents = models.BooleanField(default=False)
    parents_told_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-visited_at"]
        indexes = [models.Index(fields=["student", "visited_at"])]

    def __str__(self) -> str:
        return f"{self.student} · {self.visited_at:%d %b %Y %H:%M}"

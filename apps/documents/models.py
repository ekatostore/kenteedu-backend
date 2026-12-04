"""Documents, in each school's own database (the optional Documents module). The files
themselves are in storage (storage.py); a row here says what a file is and who may see it.

- Student files: birth certificate, previous report, transfer letter…, on the student's
  profile. Parents may upload for their child; the office accepts or rejects each one.
  Parents see only what's shared with them (and what they uploaded).
- Staff files: CV, certificates, appointment letter, contract…, on the staff profile. The
  member of staff sees their own; otherwise only whole-school staff who manage staff.
- The school library: policies, circulars, forms and handbooks in folders, each shared with
  staff, parents, students or everyone.

A document can have an expiry date: the office (and the member of staff, for their own) is
told 30 days before and on the day.
"""

from django.conf import settings
from django.db import models

from apps.core.models import BaseModel

OWNERS = ("library", "student", "staff")

CATEGORIES = {
    "student": {
        "birth_certificate": "Birth certificate",
        "previous_report": "Previous report",
        "transfer_letter": "Transfer letter",
        "medical": "Medical form",
        "id_document": "ID document",
        "admission_form": "Admission form",
        "other": "Other",
    },
    "staff": {
        "cv": "CV",
        "certificate": "Certificate",
        "appointment_letter": "Appointment letter",
        "contract": "Contract",
        "id_document": "ID document",
        "licence": "Teaching licence",
        "other": "Other",
    },
    "library": {
        "policy": "Policy",
        "circular": "Circular",
        "form": "Form",
        "handbook": "Handbook",
        "timetable": "Timetable",
        "other": "Other",
    },
}


class Folder(BaseModel):
    name = models.CharField(max_length=80)
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["position", "name"]

    def __str__(self) -> str:
        return self.name


class Document(BaseModel):
    class Audience(models.TextChoices):
        STAFF = "staff", "Staff"
        PARENTS = "parents", "Parents"
        STUDENTS = "students", "Students"
        EVERYONE = "everyone", "Everyone"

    class Status(models.TextChoices):
        ACCEPTED = "accepted", "Accepted"
        WAITING = "waiting", "Waiting for review"
        REJECTED = "rejected", "Rejected"

    owner = models.CharField(max_length=7, choices=[(o, o.title()) for o in OWNERS])
    student = models.ForeignKey(
        "people.Student", null=True, blank=True, on_delete=models.CASCADE, related_name="documents"
    )
    staff = models.ForeignKey(
        "people.Staff", null=True, blank=True, on_delete=models.CASCADE, related_name="documents"
    )
    folder = models.ForeignKey(
        Folder, null=True, blank=True, on_delete=models.SET_NULL, related_name="documents"
    )
    title = models.CharField(max_length=150)
    category = models.CharField(max_length=20, default="other")
    audience = models.CharField(max_length=8, choices=Audience.choices, default=Audience.STAFF)
    shared_with_family = models.BooleanField(default=False)  # student files
    notes = models.CharField(max_length=300, blank=True)
    expires_on = models.DateField(null=True, blank=True)
    expiry_told = models.CharField(max_length=7, blank=True)  # "", "soon", "expired"

    status = models.CharField(max_length=8, choices=Status.choices, default=Status.ACCEPTED)
    review_note = models.CharField(max_length=200, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)

    storage_key = models.CharField(max_length=200)
    filename = models.CharField(max_length=200)
    content_type = models.CharField(max_length=100)
    size = models.PositiveIntegerField()
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return self.title

    @property
    def category_label(self) -> str:
        return CATEGORIES.get(self.owner, {}).get(self.category, "Other")

"""The library, in each school's own database (the optional Library module).

A book (a title) has copies; each copy has its own accession number (LIB-00213), so the
library knows exactly which copy is out, lost or damaged; barcode scanners that type the
number work at the desk. Students and staff borrow, up to a limit for a number of days
(LibrarySettings). There are no fines; a lost or damaged copy can be charged on the
student's fees invoice.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.core.models import BaseModel, TimeStampedModel

MONEY = {"max_digits": 10, "decimal_places": 2}


class LibrarySettings(TimeStampedModel):
    student_limit = models.PositiveSmallIntegerField(default=2)
    student_days = models.PositiveSmallIntegerField(default=14)
    staff_limit = models.PositiveSmallIntegerField(default=5)
    staff_days = models.PositiveSmallIntegerField(default=30)
    reminders = models.BooleanField(default=True)
    prefix = models.CharField(max_length=10, default="LIB-")
    next_number = models.PositiveIntegerField(default=1)

    @classmethod
    def current(cls) -> "LibrarySettings":
        return cls.objects.order_by("pk").first() or cls.objects.create()


class Book(BaseModel):
    title = models.CharField(max_length=200)
    authors = models.CharField(max_length=200, blank=True)
    isbn = models.CharField(max_length=20, blank=True, db_index=True)
    publisher = models.CharField(max_length=120, blank=True)
    year = models.PositiveSmallIntegerField(null=True, blank=True)
    category = models.CharField(max_length=60, blank=True)  # Textbook, Novel, Reference…
    subject = models.ForeignKey(
        "academics.Subject", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    shelf = models.CharField(max_length=40, blank=True)
    notes = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["title"]

    def __str__(self) -> str:
        return self.title


class Copy(BaseModel):
    class Status(models.TextChoices):
        AVAILABLE = "available", "Available"
        ON_LOAN = "on_loan", "On loan"
        DAMAGED = "damaged", "Damaged"
        LOST = "lost", "Lost"
        WITHDRAWN = "withdrawn", "Withdrawn"

    book = models.ForeignKey(Book, on_delete=models.CASCADE, related_name="copies")
    accession_number = models.CharField(max_length=30)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.AVAILABLE)
    condition = models.CharField(max_length=200, blank=True)
    acquired_on = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["accession_number"]
        constraints = [
            models.UniqueConstraint(
                fields=["accession_number"],
                condition=Q(deleted_at__isnull=True),
                name="library_one_live_accession_number",
            )
        ]

    def __str__(self) -> str:
        return f"{self.accession_number} · {self.book}"


class Loan(BaseModel):
    class Outcome(models.TextChoices):
        OUT = "out", "On loan"
        RETURNED = "returned", "Returned"
        RETURNED_DAMAGED = "damaged", "Returned damaged"
        LOST = "lost", "Lost"

    copy = models.ForeignKey(Copy, on_delete=models.PROTECT, related_name="loans")
    student = models.ForeignKey(
        "people.Student", null=True, blank=True, on_delete=models.PROTECT, related_name="loans"
    )
    staff = models.ForeignKey(
        "people.Staff", null=True, blank=True, on_delete=models.PROTECT, related_name="loans"
    )
    borrowed_on = models.DateField()
    due_on = models.DateField()
    returned_on = models.DateField(null=True, blank=True)
    outcome = models.CharField(max_length=8, choices=Outcome.choices, default=Outcome.OUT)
    renewals = models.PositiveSmallIntegerField(default=0)
    note = models.CharField(max_length=300, blank=True)
    charge = models.DecimalField(**MONEY, null=True, blank=True)  # lost or damaged
    charged_on_invoice = models.CharField(max_length=20, blank=True)  # the invoice number
    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    returned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    reminded_on = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["-borrowed_on", "-created_at"]
        indexes = [models.Index(fields=["outcome", "due_on"])]

    def __str__(self) -> str:
        return f"{self.copy} → {self.student or self.staff}"

    @property
    def borrower(self):
        return self.student or self.staff

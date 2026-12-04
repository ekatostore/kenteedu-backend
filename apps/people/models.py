"""Students, guardians and staff, in each school's own database (TENANT_APP_LABELS).

- Student: the record (kept for good: withdrawn and transferred students stay, read-only).
- Enrollment: which class a student is in, each academic year.
- Guardian: a parent or carer; one guardian can have many children (siblings share them).
- Staff: an employee. Most have a SchoolAccount (they sign in); some don't.
"""

import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.core.fields import EncryptedTextField
from apps.core.models import BaseModel, TimeStampedModel


class Gender(models.TextChoices):
    MALE = "male", "Male"
    FEMALE = "female", "Female"


class Student(BaseModel):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"  # saved as draft / documents missing
        ACTIVE = "active", "Active"
        WITHDRAWN = "withdrawn", "Withdrawn"
        TRANSFERRED = "transferred", "Transferred"
        GRADUATED = "graduated", "Graduated"

    admission_number = models.CharField(max_length=30)
    first_name = models.CharField(max_length=60)
    middle_name = models.CharField(max_length=60, blank=True)
    last_name = models.CharField(max_length=60)
    date_of_birth = models.DateField(null=True, blank=True)
    gender = models.CharField(max_length=6, choices=Gender.choices)
    nationality = models.CharField(max_length=40, default="Ghanaian", blank=True)
    religion = models.CharField(max_length=40, blank=True)
    home_languages = models.CharField(max_length=100, blank=True)
    address = models.CharField(max_length=250, blank=True)
    digital_address = models.CharField(max_length=20, blank=True)
    house = models.CharField(max_length=40, blank=True)
    # A photo for the profile and ID card (in the documents storage; services/photos.py).
    photo_key = models.CharField(max_length=200, blank=True)
    photo_at = models.DateTimeField(null=True, blank=True)

    admission_date = models.DateField()
    previous_school = models.CharField(max_length=150, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.ACTIVE)
    # Set when a student account (portal) is created for them.
    account = models.OneToOneField(
        "access.SchoolAccount",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="student",
    )

    # Leaving (screen 05/09)
    left_on = models.DateField(null=True, blank=True)
    leaving_reason = models.CharField(max_length=20, blank=True)
    new_school = models.CharField(max_length=150, blank=True)
    leaving_note = models.TextField(blank=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["last_name", "first_name"]
        constraints = [
            models.UniqueConstraint(
                fields=["admission_number"],
                condition=Q(deleted_at__isnull=True),
                name="people_student_unique_admission_number",
            )
        ]
        indexes = [
            models.Index(fields=["status"]),
            models.Index(fields=["last_name", "first_name"]),
        ]

    def __str__(self) -> str:
        return self.full_name

    @property
    def full_name(self) -> str:
        return " ".join(p for p in (self.first_name, self.middle_name, self.last_name) if p)

    @property
    def short_name(self) -> str:
        return f"{self.first_name} {self.last_name}"


class StudentHealth(TimeStampedModel):
    """Health module. Visible only to people allowed to see health records (the school
    nurse, admins, class teachers). Medical details are encrypted at rest."""

    student = models.OneToOneField(Student, on_delete=models.CASCADE, related_name="health")
    blood_group = models.CharField(max_length=8, blank=True)
    allergies = EncryptedTextField(blank=True, default="")
    conditions = EncryptedTextField(blank=True, default="")
    doctor = EncryptedTextField(blank=True, default="")  # family doctor / clinic and phone
    emergency_phone = models.CharField(max_length=16, blank=True)


class Enrollment(TimeStampedModel):
    """A student's class in one academic year. One per student per year."""

    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name="enrollments")
    year = models.ForeignKey(
        "academics.AcademicYear", on_delete=models.PROTECT, related_name="enrollments"
    )
    school_class = models.ForeignKey(
        "academics.SchoolClass", on_delete=models.PROTECT, related_name="enrollments"
    )
    enrolled_on = models.DateField()
    left_on = models.DateField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["student", "year"], name="people_one_class_per_year")
        ]


class Guardian(BaseModel):
    full_name = models.CharField(max_length=150)
    phone = models.CharField(max_length=16)  # E.164
    email = models.EmailField(blank=True)
    occupation = models.CharField(max_length=80, blank=True)
    address = models.CharField(max_length=250, blank=True)
    account = models.OneToOneField(
        "access.SchoolAccount",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="guardian",
    )

    class Meta:
        ordering = ["full_name"]
        constraints = [
            # Siblings share a guardian: one record per phone number.
            models.UniqueConstraint(
                fields=["phone"],
                condition=Q(deleted_at__isnull=True),
                name="people_guardian_unique_phone",
            )
        ]

    def __str__(self) -> str:
        return self.full_name

    @property
    def portal_status(self) -> str:
        """'active', 'invited' or 'none' (the Portal column)."""
        if self.account is None:
            return "none"
        return (
            "active"
            if self.account.status == "active"
            else ("invited" if self.account.status == "invited" else "none")
        )


class StudentGuardian(TimeStampedModel):
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name="guardian_links")
    guardian = models.ForeignKey(Guardian, on_delete=models.CASCADE, related_name="child_links")
    relationship = models.CharField(max_length=20, default="Guardian")
    is_primary = models.BooleanField(default=False)
    can_pick_up = models.BooleanField(default=True)
    receives_invoices = models.BooleanField(default=True)

    class Meta:
        ordering = ["-is_primary", "created_at"]
        constraints = [
            models.UniqueConstraint(fields=["student", "guardian"], name="people_link_once")
        ]


class Staff(BaseModel):
    class StaffType(models.TextChoices):
        TEACHING = "teaching", "Teaching"
        NON_TEACHING = "non_teaching", "Non-teaching"

    class Contract(models.TextChoices):
        FULL_TIME = "full_time", "Full-time"
        PART_TIME = "part_time", "Part-time"
        CONTRACT = "contract", "Fixed-term contract"
        NATIONAL_SERVICE = "national_service", "National service"
        VOLUNTEER = "volunteer", "Volunteer"

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        ON_LEAVE = "on_leave", "On leave"
        FORMER = "former", "Former staff"

    staff_id = models.CharField(max_length=20)
    title = models.CharField(max_length=10, blank=True)  # Mr., Mrs., Ms., Dr., Rev.
    first_name = models.CharField(max_length=60)
    last_name = models.CharField(max_length=60)
    gender = models.CharField(max_length=6, choices=Gender.choices, blank=True)
    phone = models.CharField(max_length=16)
    email = models.EmailField(blank=True)
    photo_key = models.CharField(max_length=200, blank=True)
    photo_at = models.DateTimeField(null=True, blank=True)
    date_of_birth = models.DateField(null=True, blank=True)
    ghana_card_number = EncryptedTextField(blank=True, default="")
    ssnit_number = EncryptedTextField(blank=True, default="")

    staff_type = models.CharField(
        max_length=12, choices=StaffType.choices, default=StaffType.TEACHING
    )
    department = models.ForeignKey(
        "academics.Department",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="staff",
    )
    position = models.CharField(max_length=80, blank=True)
    date_joined = models.DateField(null=True, blank=True)
    contract = models.CharField(max_length=16, choices=Contract.choices, default="full_time")
    qualification = models.CharField(max_length=150, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)
    left_on = models.DateField(null=True, blank=True)

    account = models.OneToOneField(
        "access.SchoolAccount",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="staff",
    )

    class Meta:
        ordering = ["last_name", "first_name"]
        verbose_name_plural = "staff"
        constraints = [
            models.UniqueConstraint(
                fields=["staff_id"],
                condition=Q(deleted_at__isnull=True),
                name="people_staff_unique_id",
            )
        ]

    def __str__(self) -> str:
        return self.full_name

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}"


class StudentImport(TimeStampedModel):
    """One run of "Import students" (screen 05/07): the uploaded rows, the column mapping
    and, once done, what happened. Kept for 30 days for the audit trail."""

    class Status(models.TextChoices):
        UPLOADED = "uploaded", "Uploaded"
        IMPORTING = "importing", "Importing"
        IMPORTED = "imported", "Imported"
        FAILED = "failed", "Failed"

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    filename = models.CharField(max_length=200)
    rows = models.JSONField(default=list)  # header + data rows, as text
    mapping = models.JSONField(default=list)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.UPLOADED)
    result = models.JSONField(default=dict, blank=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )


class PromotionMark(TimeStampedModel):
    """A student marked before promotion (screen 05/08): repeating, leaving, or explicitly
    promoted (overriding the "by results" rule)."""

    class Outcome(models.TextChoices):
        PROMOTE = "promote", "Promote"
        REPEAT = "repeat", "Repeat the year"
        LEAVE = "leave", "Leaving the school"

    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name="promotion_marks")
    year = models.ForeignKey(
        "academics.AcademicYear", on_delete=models.CASCADE, related_name="promotion_marks"
    )
    outcome = models.CharField(max_length=8, choices=Outcome.choices)
    note = models.CharField(max_length=200, blank=True)
    marked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["student", "year"], name="people_one_mark_per_year")
        ]


class PromotionRun(TimeStampedModel):
    """One year's promotion. At most one that isn't undone or failed per pair of years."""

    class Status(models.TextChoices):
        RUNNING = "running", "Running"
        DONE = "done", "Done"
        FAILED = "failed", "Failed"
        UNDONE = "undone", "Undone"

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    from_year = models.ForeignKey(
        "academics.AcademicYear", on_delete=models.PROTECT, related_name="promotions_out"
    )
    to_year = models.ForeignKey(
        "academics.AcademicYear", on_delete=models.PROTECT, related_name="promotions_in"
    )
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.RUNNING)
    rule = models.CharField(max_length=20, default="all_unless_marked")
    options = models.JSONField(default=dict, blank=True)  # pass mark, targets, choices
    counts = models.JSONField(default=dict, blank=True)
    error = models.TextField(blank=True)
    started_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    finished_at = models.DateTimeField(null=True, blank=True)
    undone_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["from_year"],
                condition=Q(status__in=["running", "done"]),
                name="people_one_live_promotion_per_year",
            )
        ]


class PromotionEntry(models.Model):
    """What promotion did to one student, so it can be undone."""

    run = models.ForeignKey(PromotionRun, on_delete=models.CASCADE, related_name="entries")
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name="+")
    from_class = models.ForeignKey(
        "academics.SchoolClass", on_delete=models.PROTECT, related_name="+"
    )
    to_class = models.ForeignKey(
        "academics.SchoolClass", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    outcome = models.CharField(max_length=8)
    enrollment = models.ForeignKey(
        Enrollment, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )  # the new year's enrollment it made
    previous_status = models.CharField(max_length=12, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["run", "student"], name="people_one_entry_per_run")
        ]

    def __str__(self) -> str:
        return f"{self.student_id}: {self.outcome}"

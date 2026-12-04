"""The academic structure of a school, in its own database (TENANT_APP_LABELS):
years and terms, grading scales, grade levels and classes, and departments.

Students, subjects, timetables and results (later phases) hang off these.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.core.models import BaseModel, TimeStampedModel

from . import templates


class AcademicYear(BaseModel):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        CURRENT = "current", "Current"
        CLOSED = "closed", "Closed · read-only"
        ARCHIVED = "archived", "Archived"

    name = models.CharField(max_length=9)  # "2026/2027"
    starts_on = models.DateField()
    ends_on = models.DateField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)

    class Meta:
        ordering = ["-starts_on"]
        constraints = [
            models.UniqueConstraint(
                fields=["name"],
                condition=Q(deleted_at__isnull=True),
                name="academics_year_unique_live_name",
            ),
            # At most one current year.
            models.UniqueConstraint(
                fields=["status"],
                condition=Q(status="current", deleted_at__isnull=True),
                name="academics_one_current_year",
            ),
        ]

    def __str__(self) -> str:
        return self.name

    @property
    def short_name(self) -> str:
        """'2026/2027' → '2026/27' (the header's term picker)."""
        first, _, second = self.name.partition("/")
        return f"{first}/{second[-2:]}" if second else self.name

    @property
    def is_editable(self) -> bool:
        return self.status in {self.Status.DRAFT, self.Status.CURRENT}


class Term(BaseModel):
    year = models.ForeignKey(AcademicYear, on_delete=models.CASCADE, related_name="terms")
    number = models.PositiveSmallIntegerField()
    name = models.CharField(max_length=30)  # "Term 1"
    starts_on = models.DateField()
    ends_on = models.DateField()
    break_starts_on = models.DateField(null=True, blank=True)  # mid-term break
    break_ends_on = models.DateField(null=True, blank=True)
    # Closing a term (screen 06/12) locks its attendance and results. An admin can reopen it.
    closed_at = models.DateTimeField(null=True, blank=True)
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["year", "number"]
        constraints = [
            models.UniqueConstraint(
                fields=["year", "number"],
                condition=Q(deleted_at__isnull=True),
                name="academics_term_unique_number",
            )
        ]

    def __str__(self) -> str:
        return f"{self.year.short_name} · {self.name}"

    @property
    def is_closed(self) -> bool:
        return self.closed_at is not None


class GradingScale(BaseModel):
    name = models.CharField(max_length=60)
    template = models.CharField(max_length=20, blank=True)  # the preset it started from
    class_score_weight = models.PositiveSmallIntegerField(default=30)
    exam_weight = models.PositiveSmallIntegerField(default=70)
    rounding = models.CharField(
        max_length=12, choices=list(templates.ROUNDING.items()), default="nearest"
    )
    is_default = models.BooleanField(default=False)

    class Meta:
        ordering = ["-is_default", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["name"],
                condition=Q(deleted_at__isnull=True),
                name="academics_scale_unique_live_name",
            )
        ]

    def __str__(self) -> str:
        return self.name


class GradeBand(models.Model):
    """One row of a scale: grade '1' for 80–100, "Highest", remark "Excellent"."""

    scale = models.ForeignKey(GradingScale, on_delete=models.CASCADE, related_name="bands")
    grade = models.CharField(max_length=6)
    low = models.PositiveSmallIntegerField()
    high = models.PositiveSmallIntegerField()
    interpretation = models.CharField(max_length=60, blank=True)
    remark = models.CharField(max_length=60, blank=True)

    class Meta:
        ordering = ["scale", "-high"]

    def __str__(self) -> str:
        return f"{self.grade} ({self.low}–{self.high})"


class GradeLevel(BaseModel):
    """'Primary 1'. Students move up this order at the end of the year."""

    name = models.CharField(max_length=40)
    stage = models.CharField(max_length=40, blank=True)  # "Lower Primary"
    group = models.CharField(
        max_length=15, choices=list(templates.STAGE_GROUPS.items()), default="other"
    )
    position = models.PositiveSmallIntegerField(default=0)
    default_capacity = models.PositiveSmallIntegerField(default=35)
    grading_scale = models.ForeignKey(
        GradingScale, null=True, blank=True, on_delete=models.SET_NULL, related_name="levels"
    )

    class Meta:
        ordering = ["position", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["name"],
                condition=Q(deleted_at__isnull=True),
                name="academics_level_unique_live_name",
            )
        ]

    def __str__(self) -> str:
        return self.name


class SchoolClass(BaseModel):
    """A class (section) of a grade level: 'JHS 1' + 'A' → 'JHS 1A'."""

    level = models.ForeignKey(GradeLevel, on_delete=models.CASCADE, related_name="classes")
    section = models.CharField(max_length=20)  # "A", or "Science"
    room = models.CharField(max_length=40, blank=True)
    capacity = models.PositiveSmallIntegerField(default=35)
    class_teacher = models.ForeignKey(
        "access.SchoolAccount",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="classes_taught",
    )
    # Multi-Campus: the class's site; its students belong there too. Empty: one campus.
    campus = models.ForeignKey(
        "campuses.Campus", null=True, blank=True, on_delete=models.PROTECT, related_name="classes"
    )

    class Meta:
        ordering = ["level__position", "section"]
        verbose_name_plural = "classes"
        constraints = [
            models.UniqueConstraint(
                fields=["level", "section"],
                condition=Q(deleted_at__isnull=True),
                name="academics_class_unique_section",
            )
        ]

    def __str__(self) -> str:
        return self.name

    @property
    def name(self) -> str:
        """'JHS 1A' for one-letter sections, 'SHS 1 Science' for longer ones."""
        joiner = "" if len(self.section) <= 2 else " "
        return f"{self.level.name}{joiner}{self.section}"


class Department(BaseModel):
    name = models.CharField(max_length=60)
    head = models.ForeignKey(
        "access.SchoolAccount",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="departments_headed",
    )
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["position", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["name"],
                condition=Q(deleted_at__isnull=True),
                name="academics_department_unique_live_name",
            )
        ]

    def __str__(self) -> str:
        return self.name


class Subject(BaseModel):
    """The subject catalogue (screen 06/03)."""

    class Kind(models.TextChoices):
        CORE = "core", "Core"
        ELECTIVE = "elective", "Elective"

    code = models.CharField(max_length=10)
    name = models.CharField(max_length=80)
    department = models.ForeignKey(
        Department, null=True, blank=True, on_delete=models.SET_NULL, related_name="subjects"
    )
    levels = models.ManyToManyField(GradeLevel, blank=True, related_name="subjects")
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.CORE)
    periods_per_week = models.PositiveSmallIntegerField(default=4)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["code"],
                condition=Q(deleted_at__isnull=True),
                name="academics_subject_unique_code",
            )
        ]

    def __str__(self) -> str:
        return self.name


class ClassSubject(TimeStampedModel):
    """Who teaches a subject in a class, and how often (the class–subject–teacher table)."""

    school_class = models.ForeignKey(
        SchoolClass, on_delete=models.CASCADE, related_name="subject_assignments"
    )
    subject = models.ForeignKey(Subject, on_delete=models.CASCADE, related_name="assignments")
    teacher = models.ForeignKey(
        "people.Staff",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="assignments",
    )
    periods_per_week = models.PositiveSmallIntegerField(default=4)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["school_class", "subject"], name="academics_subject_once_per_class"
            )
        ]


class CalendarEvent(BaseModel):
    """A date on the school calendar (Speech Day, PTA meeting), for the dashboards' "Coming
    up" and "School calendar". Term dates and published exam timetables join in on their own
    (services/calendar.py)."""

    class Audience(models.TextChoices):
        EVERYONE = "everyone", "Everyone"
        STAFF = "staff", "Staff"
        PARENTS = "parents", "Parents"
        STUDENTS = "students", "Students"

    title = models.CharField(max_length=120)
    starts_on = models.DateField()
    ends_on = models.DateField(null=True, blank=True)  # several days ("Inter-house sports week")
    starts_at = models.TimeField(null=True, blank=True)
    location = models.CharField(max_length=80, blank=True)
    audience = models.CharField(max_length=10, choices=Audience.choices, default=Audience.EVERYONE)
    note = models.CharField(max_length=300, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["starts_on", "starts_at"]
        indexes = [models.Index(fields=["starts_on"])]

    def __str__(self) -> str:
        return f"{self.starts_on} {self.title}"

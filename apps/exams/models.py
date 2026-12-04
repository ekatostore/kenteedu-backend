"""Exams and results, in each school's own database (TENANT_APP_LABELS).

- Assessment: an exam, test, project or homework in a term, for some classes, for every
  subject or one. It counts toward the class score, the exam or nothing.
- Score: one student's raw score in one assessment and subject (or absent / exempt).
- GradeSheet: one class × subject × term, the unit teachers submit and the head approves.
- ReportCard: one student × term: the class teacher's words and whether it's published.
- ExamPaper: a sitting on the exam timetable.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.core.models import BaseModel, TimeStampedModel

from . import rules


class Assessment(BaseModel):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"  # not yet in teachers' gradebooks
        OPEN = "open", "Open"  # shown as Scheduled / Grading / Complete

    name = models.CharField(max_length=80)
    kind = models.CharField(max_length=12, choices=list(rules.KINDS.items()), default="exam")
    term = models.ForeignKey("academics.Term", on_delete=models.PROTECT, related_name="assessments")
    component = models.CharField(
        max_length=5, choices=list(rules.COMPONENTS.items()), default=rules.EXAM
    )
    max_score = models.DecimalField(max_digits=6, decimal_places=2, default=100)
    weight = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    subject = models.ForeignKey(
        "academics.Subject",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="assessments",
        help_text="Empty = every subject the classes take.",
    )
    classes = models.ManyToManyField("academics.SchoolClass", related_name="assessments")
    starts_on = models.DateField(null=True, blank=True)
    ends_on = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=6, choices=Status.choices, default=Status.OPEN)
    timetable_published_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["starts_on", "name"]

    def __str__(self) -> str:
        return self.name


class Score(TimeStampedModel):
    assessment = models.ForeignKey(Assessment, on_delete=models.CASCADE, related_name="scores")
    student = models.ForeignKey("people.Student", on_delete=models.CASCADE, related_name="scores")
    subject = models.ForeignKey(
        "academics.Subject", on_delete=models.CASCADE, related_name="scores"
    )
    value = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    mark = models.CharField(max_length=6, choices=list(rules.MARKS.items()), blank=True)
    entered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["assessment", "student", "subject"], name="exams_one_score"
            ),
        ]
        indexes = [models.Index(fields=["subject", "student"])]


class GradeSheet(BaseModel):
    class Status(models.TextChoices):
        DRAFT = "draft", "Not submitted"
        SUBMITTED = "submitted", "Waiting for approval"
        APPROVED = "approved", "Approved"
        RETURNED = "returned", "Sent back"

    term = models.ForeignKey(
        "academics.Term", on_delete=models.PROTECT, related_name="grade_sheets"
    )
    school_class = models.ForeignKey(
        "academics.SchoolClass", on_delete=models.PROTECT, related_name="grade_sheets"
    )
    subject = models.ForeignKey(
        "academics.Subject", on_delete=models.PROTECT, related_name="grade_sheets"
    )
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    remarks = models.JSONField(default=dict, blank=True)  # student public id → remark
    submitted_at = models.DateTimeField(null=True, blank=True)
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    return_note = models.CharField(max_length=500, blank=True)
    reminded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["term", "school_class", "subject"],
                condition=Q(deleted_at__isnull=True),
                name="exams_one_sheet",
            ),
        ]
        indexes = [models.Index(fields=["term", "status"])]

    def __str__(self) -> str:
        return f"{self.school_class} · {self.subject}"


class ReportCard(BaseModel):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        PUBLISHED = "published", "Published"

    term = models.ForeignKey(
        "academics.Term", on_delete=models.PROTECT, related_name="report_cards"
    )
    student = models.ForeignKey(
        "people.Student", on_delete=models.CASCADE, related_name="report_cards"
    )
    school_class = models.ForeignKey(
        "academics.SchoolClass", on_delete=models.PROTECT, related_name="report_cards"
    )
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    conduct = models.CharField(max_length=300, blank=True)
    interests = models.CharField(max_length=300, blank=True)
    class_teacher_remark = models.CharField(max_length=600, blank=True)
    head_remark = models.CharField(max_length=600, blank=True)
    promoted_to = models.CharField(max_length=40, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)
    published_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["term", "student"],
                condition=Q(deleted_at__isnull=True),
                name="exams_one_report_card",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.student} · {self.term}"


class ExamPaper(BaseModel):
    assessment = models.ForeignKey(Assessment, on_delete=models.CASCADE, related_name="papers")
    subject = models.ForeignKey(
        "academics.Subject", on_delete=models.CASCADE, related_name="exam_papers"
    )
    levels = models.ManyToManyField("academics.GradeLevel", related_name="exam_papers")
    date = models.DateField()
    starts_at = models.TimeField()
    ends_at = models.TimeField()
    venue = models.CharField(max_length=60, blank=True)
    invigilators = models.ManyToManyField("people.Staff", blank=True, related_name="invigilating")

    class Meta:
        ordering = ["date", "starts_at"]

    def __str__(self) -> str:
        return f"{self.subject} · {self.date:%d %b}"


class ReportSettings(TimeStampedModel):
    """How report cards look (one row, pk=1)."""

    head_title = models.CharField(max_length=40, default="Head of school")
    head_name = models.CharField(max_length=80, blank=True)
    show_positions = models.BooleanField(default=True)  # some schools don't rank pupils
    show_attendance = models.BooleanField(default=True)

    @classmethod
    def load(cls) -> "ReportSettings":
        return cls.objects.get_or_create(pk=1)[0]

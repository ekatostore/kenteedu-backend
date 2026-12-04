"""Lesson notes, in each school's own database (TENANT_APP_LABELS).

A lesson note is a teacher's plan for one subject for one teaching week, for one class or
several streams of the same level (JHS 1A and 1B). It follows the NaCCA standards-based
format: strand, sub-strand, content standard, indicators, competencies, materials (TLMs),
and each lesson in three phases (starter, new learning, reflection). Teachers submit it
before the week starts; the subject's head of department or an admin approves it or sends
it back with a comment.
"""

from django.conf import settings
from django.db import models

from apps.core.models import BaseModel, TimeStampedModel


class LessonNote(BaseModel):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        SUBMITTED = "submitted", "Waiting for review"
        APPROVED = "approved", "Approved"
        RETURNED = "returned", "Sent back"

    term = models.ForeignKey("academics.Term", on_delete=models.PROTECT, related_name="+")
    week_starting = models.DateField(help_text="The Monday of the teaching week.")
    subject = models.ForeignKey("academics.Subject", on_delete=models.PROTECT, related_name="+")
    classes = models.ManyToManyField("academics.SchoolClass", related_name="lesson_notes")
    teacher = models.ForeignKey(
        "access.SchoolAccount", on_delete=models.PROTECT, related_name="lesson_notes"
    )

    # The curriculum (NaCCA): what the week's lessons cover.
    strand = models.CharField(max_length=200, blank=True)
    sub_strand = models.CharField(max_length=200, blank=True)
    content_standard = models.TextField(blank=True)
    indicators = models.TextField(blank=True, help_text="Learning indicators, with codes.")
    performance_indicators = models.TextField(
        blank=True, help_text="Objectives: by the end of the week, learners can…"
    )
    core_competencies = models.TextField(blank=True)
    key_words = models.CharField(max_length=300, blank=True)
    materials = models.TextField(blank=True, help_text="Teaching and learning materials (TLMs).")
    references = models.TextField(blank=True)
    # Each lesson: {"date", "duration", "starter", "main", "reflection", "assessment"}.
    lessons = models.JSONField(default=list, blank=True)
    subject_notes = models.TextField(blank=True, help_text="The notes learners copy or study.")

    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    submitted_at = models.DateTimeField(null=True, blank=True)
    submitted_late = models.BooleanField(default=False)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    review_comment = models.CharField(max_length=1000, blank=True)

    class Meta:
        ordering = ["-week_starting", "subject__name"]
        indexes = [
            models.Index(fields=["week_starting", "status"]),
            models.Index(fields=["teacher", "week_starting"]),
        ]

    def __str__(self) -> str:
        return f"{self.subject} · week of {self.week_starting:%d %b %Y}"


class LessonNoteSettings(TimeStampedModel):
    """One row per school: when notes are due, and whether teachers are reminded."""

    due_weekday = models.PositiveSmallIntegerField(
        default=4, help_text="0 = Monday … 6 = Sunday, in the week before the notes' week."
    )
    reminders = models.BooleanField(default=True)

    @classmethod
    def current(cls) -> "LessonNoteSettings":
        found = cls.objects.order_by("pk").first()
        return found or cls.objects.create()

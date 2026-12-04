"""Attendance, in each school's own database (TENANT_APP_LABELS).

- AttendanceSettings: one row (pk=1): registers a day, the target and follow-up lines.
- Register: one class, one date, one session (morning / afternoon). Draft until submitted.
- Mark: one student's status in a register, with a note.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.core.models import BaseModel, TimeStampedModel

from . import rules


class AttendanceSettings(TimeStampedModel):
    class Sessions(models.TextChoices):
        MORNING = "morning", "Morning register only"
        BOTH = "morning_afternoon", "Morning and afternoon registers"

    sessions = models.CharField(max_length=20, choices=Sessions.choices, default=Sessions.MORNING)
    target_rate = models.PositiveSmallIntegerField(default=95)  # "Target 95%"
    follow_up_below = models.PositiveSmallIntegerField(default=90)  # "Students below 90%"
    sms_absent_default = models.BooleanField(default=True)  # the box on the register
    change_window_days = models.PositiveSmallIntegerField(default=7)

    @classmethod
    def load(cls) -> "AttendanceSettings":
        return cls.objects.get_or_create(pk=1)[0]

    @property
    def session_keys(self) -> list[str]:
        return ["morning", "afternoon"] if self.sessions == self.Sessions.BOTH else ["morning"]

    @property
    def registers_per_day(self) -> int:
        return len(self.session_keys)


class Register(BaseModel):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        SUBMITTED = "submitted", "Submitted"

    school_class = models.ForeignKey(
        "academics.SchoolClass", on_delete=models.PROTECT, related_name="registers"
    )
    date = models.DateField()
    session = models.CharField(
        max_length=10, choices=list(rules.SESSIONS.items()), default="morning"
    )
    term = models.ForeignKey("academics.Term", on_delete=models.PROTECT, related_name="registers")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    taken_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    submitted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-date", "session"]
        constraints = [
            models.UniqueConstraint(
                fields=["school_class", "date", "session"],
                condition=Q(deleted_at__isnull=True),
                name="attendance_one_register",
            ),
        ]
        indexes = [models.Index(fields=["term", "status", "date"])]

    def __str__(self) -> str:
        return f"{self.school_class} · {self.date:%d %b %Y} · {self.get_session_display()}"


class Mark(TimeStampedModel):
    register = models.ForeignKey(Register, on_delete=models.CASCADE, related_name="marks")
    student = models.ForeignKey(
        "people.Student", on_delete=models.CASCADE, related_name="attendance_marks"
    )
    status = models.CharField(max_length=8, choices=list(rules.STATUSES.items()))
    note = models.CharField(max_length=200, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["register", "student"], name="attendance_mark_once"),
        ]
        indexes = [models.Index(fields=["student", "status"])]

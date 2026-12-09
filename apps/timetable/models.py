import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.core.models import BaseModel, TimeStampedModel

from . import rules


class SchoolDay(TimeStampedModel):
    days = models.JSONField(default=list)

    @classmethod
    def load(cls) -> "SchoolDay":
        day, created = cls.objects.get_or_create(pk=1, defaults={"days": list(rules.DEFAULT_DAYS)})
        if created:
            Period.objects.bulk_create(
                [
                    Period(
                        position=i,
                        starts_at=p.starts_at,
                        ends_at=p.ends_at,
                        kind=p.kind,
                        label=p.label,
                    )
                    for i, p in enumerate(rules.DEFAULT_DAY)
                ]
            )
        return day


class Period(TimeStampedModel):
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    position = models.PositiveSmallIntegerField()
    starts_at = models.TimeField()
    ends_at = models.TimeField()
    kind = models.CharField(
        max_length=10, choices=list(rules.PERIOD_KINDS.items()), default=rules.LESSON
    )
    label = models.CharField(max_length=30, blank=True)

    class Meta:
        ordering = ["position"]

    def __str__(self) -> str:
        return f"{self.starts_at:%H:%M}–{self.ends_at:%H:%M}"


class Timetable(BaseModel):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        PUBLISHED = "published", "Published"
        ARCHIVED = "archived", "Archived"

    school_class = models.ForeignKey(
        "academics.SchoolClass", on_delete=models.CASCADE, related_name="timetables"
    )
    term = models.ForeignKey("academics.Term", on_delete=models.CASCADE, related_name="timetables")
    version = models.PositiveSmallIntegerField(default=1)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    published_at = models.DateTimeField(null=True, blank=True)
    published_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["-version"]
        constraints = [
            models.UniqueConstraint(
                fields=["school_class", "term", "version"], name="timetable_unique_version"
            ),
            models.UniqueConstraint(
                fields=["school_class", "term"],
                condition=Q(status="draft", deleted_at__isnull=True),
                name="timetable_one_draft",
            ),
            models.UniqueConstraint(
                fields=["school_class", "term"],
                condition=Q(status="published", deleted_at__isnull=True),
                name="timetable_one_published",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.school_class} · {self.term.name} · v{self.version}"


class Lesson(TimeStampedModel):
    timetable = models.ForeignKey(Timetable, on_delete=models.CASCADE, related_name="lessons")
    day = models.PositiveSmallIntegerField()
    period = models.ForeignKey(Period, on_delete=models.CASCADE, related_name="lessons")
    assignment = models.ForeignKey(
        "academics.ClassSubject", on_delete=models.CASCADE, related_name="lessons"
    )
    room = models.CharField(max_length=40, blank=True)

    class Meta:
        ordering = ["day", "period__position"]
        constraints = [
            models.UniqueConstraint(
                fields=["timetable", "day", "period"], name="timetable_one_lesson_per_slot"
            ),
        ]
        indexes = [models.Index(fields=["day", "period"])]

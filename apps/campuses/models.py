"""Campuses of one school, in its own database (the optional Multi-Campus module).

A school with several sites (Main, Kasoa, the Annex) keeps one database, one subscription,
one academic year, grading and settings. Each class belongs to a campus, and so its
students do; a sign-in account can be limited to one or more campuses (a campus head, its
teachers and office), and then sees only those campuses' students, classes, staff, fees and
figures. Fee structures and announcements can be for one campus.
"""

from django.db import models
from django.db.models import Q

from apps.core.models import BaseModel


class Campus(BaseModel):
    name = models.CharField(max_length=80)  # "Kasoa campus"
    code = models.CharField(max_length=10, blank=True)  # "KAS", shown on lists
    address = models.CharField(max_length=200, blank=True)
    phone = models.CharField(max_length=20, blank=True)
    # Who runs it, as the school writes it ("Mrs Grace Mensah, Campus Head"). A name, not a
    # link to a staff record: the other apps point at campuses, so this one points at none.
    head = models.CharField(max_length=100, blank=True)
    position = models.PositiveSmallIntegerField(default=0)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["position", "name"]
        verbose_name_plural = "campuses"
        constraints = [
            models.UniqueConstraint(
                fields=["name"], condition=Q(deleted_at__isnull=True), name="campus_name_unique"
            )
        ]

    def __str__(self) -> str:
        return self.name

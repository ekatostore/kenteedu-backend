from django.db import models
from django.db.models import Q

from apps.core.models import BaseModel


class Campus(BaseModel):
    name = models.CharField(max_length=80)
    code = models.CharField(max_length=10, blank=True)
    address = models.CharField(max_length=200, blank=True)
    phone = models.CharField(max_length=20, blank=True)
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

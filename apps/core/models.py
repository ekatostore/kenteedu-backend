"""Building blocks every other app's models use.

- TimeStampedModel: created_at / updated_at.
- SoftDeleteModel: "deleting" a row hides it instead (Settings → Recycle bin restores it).
- BaseModel: both, plus a random public_id to use in URLs instead of the database id.
- ReferenceCounter: human-friendly numbers such as REQ-2026-0148.
"""

import uuid

from django.conf import settings
from django.db import models, transaction
from django.utils import timezone


class TimeStampedModel(models.Model):
    created_at = models.DateTimeField(default=timezone.now, editable=False, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class SoftDeleteQuerySet(models.QuerySet):
    def delete(self):  # type: ignore[override]
        """Bulk delete hides rows instead of removing them."""
        return self.update(deleted_at=timezone.now())

    def hard_delete(self):
        return super().delete()

    def alive(self):
        return self.filter(deleted_at__isnull=True)

    def deleted(self):
        return self.filter(deleted_at__isnull=False)

    def restore(self):
        return self.update(deleted_at=None, deleted_by=None)


class AliveManager(models.Manager.from_queryset(SoftDeleteQuerySet)):  # type: ignore[misc]
    """The default manager: deleted rows are invisible unless you ask for them."""

    def get_queryset(self):
        return super().get_queryset().filter(deleted_at__isnull=True)


class AllObjectsManager(models.Manager.from_queryset(SoftDeleteQuerySet)):  # type: ignore[misc]
    pass


class SoftDeleteModel(models.Model):
    deleted_at = models.DateTimeField(null=True, blank=True, db_index=True, editable=False)
    deleted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        editable=False,
    )

    objects = AliveManager()
    all_objects = AllObjectsManager()

    class Meta:
        abstract = True
        # Related lookups (message.deleted_by, reverse relations) use Django's plain base
        # manager, so they still find soft-deleted rows. Lists and .get() hide them.

    @property
    def is_deleted(self) -> bool:
        return self.deleted_at is not None

    def _soft_delete_fields(self) -> list[str]:
        fields = ["deleted_at", "deleted_by"]
        if any(field.name == "updated_at" for field in self._meta.concrete_fields):
            fields.append("updated_at")
        return fields

    def delete(self, using=None, keep_parents=False, *, by=None):  # type: ignore[override]
        self.deleted_at = timezone.now()
        self.deleted_by = by
        self.save(using=using, update_fields=self._soft_delete_fields())

    def restore(self, using=None) -> None:
        self.deleted_at = None
        self.deleted_by = None
        self.save(using=using, update_fields=self._soft_delete_fields())

    def hard_delete(self, using=None, keep_parents=False):
        return super().delete(using=using, keep_parents=keep_parents)


class BaseModel(TimeStampedModel, SoftDeleteModel):
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)

    class Meta(TimeStampedModel.Meta, SoftDeleteModel.Meta):
        abstract = True


class ReferenceCounter(models.Model):
    """Last number used per prefix and year. Rows are locked while a number is taken."""

    prefix = models.CharField(max_length=10)
    year = models.PositiveSmallIntegerField()
    last_value = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["prefix", "year"], name="unique_reference_counter"),
        ]

    def __str__(self) -> str:
        return f"{self.prefix}-{self.year}: {self.last_value}"


def format_reference(prefix: str, year: int, number: int) -> str:
    """('REQ', 2026, 148) → 'REQ-2026-0148'. Grows past four digits if ever needed."""
    return f"{prefix}-{year}-{number:04d}"


def next_number(prefix: str, *, year: int = 0, using: str = "default") -> int:
    """Take the next number in a sequence. Safe when requests arrive together."""
    with transaction.atomic(using=using):
        counter, _ = (
            ReferenceCounter.objects.using(using)
            .select_for_update()
            .get_or_create(prefix=prefix, year=year)
        )
        counter.last_value += 1
        counter.save(using=using, update_fields=["last_value"])
    return counter.last_value


def next_reference(prefix: str, *, using: str = "default") -> str:
    """Take the next number for this prefix and year: 'REQ-2026-0148'."""
    year = timezone.localdate().year
    return format_reference(prefix, year, next_number(prefix, year=year, using=using))

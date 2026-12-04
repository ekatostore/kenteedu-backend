"""Settings → Recycle bin (09/06): what was deleted in the last KEEP_DAYS days, to restore
or delete for good.

"Deleting" most records only hides them (apps.core.models.SoftDeleteModel). The kinds below
are the ones people delete from the app; each item's id is "<kind>:<public id>". Records
deleted together with their parent (a grade level's classes) are listed under the parent and
come back with it. Every morning, items older than KEEP_DAYS are deleted for good
(apps.school.tasks.empty_recycle_bin) unless something still uses them.
"""

import contextlib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from django.apps import apps as django_apps
from django.db import IntegrityError, models
from django.db.models.deletion import Collector, ProtectedError, RestrictedError
from django.utils import timezone

from apps.audit.services import SYSTEM, record_event
from apps.core.models import SoftDeleteModel
from apps.tenancy.context import atomic, database_alias

KEEP_DAYS = 30
TOGETHER = timedelta(seconds=10)  # "deleted at the same time" as its parent
PER_KIND = 500  # most a kind lists


@dataclass(frozen=True)
class Kind:
    key: str
    label: str
    model: str  # "app_label.Model"
    search: tuple[str, ...] = ("name",)  # fields the search box looks in
    name: Callable[[models.Model], str] = str
    detail: Callable[[models.Model], str] = lambda obj: ""
    related: tuple[str, ...] = ()
    parent: str = ""  # the foreign key to a parent kind
    children: tuple[tuple[str, str], ...] = ()  # (kind key, its foreign key to this)
    note: str = ""  # what restoring doesn't bring back
    on_restore: Callable[[models.Model], None] | None = None
    on_purge: Callable[[models.Model], None] | None = None  # after it's gone for good

    def model_class(self) -> type[models.Model]:
        return django_apps.get_model(self.model)


def _draft_again(announcement) -> None:
    """A scheduled announcement comes back as a draft: its time may have passed."""
    if announcement.status in ("scheduled", "sending"):
        announcement.status = "draft"
        announcement.scheduled_for = None
        announcement.save(update_fields=["status", "scheduled_for", "updated_at"])


def _drop_file(document) -> None:
    """A document deleted for good: its file goes from storage too."""
    from apps.documents import storage

    if storage.configured():
        # An orphaned file costs a little storage, nothing more.
        with contextlib.suppress(storage.StorageError):
            storage.get_storage().delete(document.storage_key)


def _whose(document) -> str:
    if document.student_id:
        return document.student.full_name
    if document.staff_id:
        return document.staff.full_name
    return "Library"


def _term(obj) -> str:
    return obj.term.name if obj.term_id else ""


KINDS: dict[str, Kind] = {
    kind.key: kind
    for kind in (
        Kind(
            "grade_level",
            "Grade level",
            "academics.GradeLevel",
            children=(("class", "level"),),
        ),
        Kind(
            "class",
            "Class",
            "academics.SchoolClass",
            search=("level__name", "section"),  # a class's name is its level's + section
            detail=lambda obj: obj.level.name,
            related=("level",),
            parent="level",
        ),
        Kind("department", "Department", "academics.Department"),
        Kind(
            "subject",
            "Subject",
            "academics.Subject",
            detail=lambda obj: obj.code,
            note="Add it back to its classes afterwards.",
        ),
        Kind("grading_scale", "Grading scale", "academics.GradingScale"),
        Kind(
            "calendar_event",
            "Calendar event",
            "academics.CalendarEvent",
            search=("title",),
            name=lambda obj: obj.title,
            detail=lambda obj: f"{obj.starts_on:%d %b %Y}",
        ),
        Kind("role", "Role", "access.Role"),
        Kind(
            "assessment",
            "Assessment",
            "exams.Assessment",
            detail=_term,
            related=("term",),
            children=(("exam_paper", "assessment"),),
        ),
        Kind(
            "exam_paper",
            "Exam paper",
            "exams.ExamPaper",
            search=("subject__name",),
            detail=lambda obj: obj.assessment.name,
            related=("assessment", "subject"),
            parent="assessment",
        ),
        Kind(
            "fee_structure",
            "Fee structure",
            "fees.FeeStructure",
            detail=_term,
            related=("term",),
        ),
        Kind("discount", "Discount", "fees.Discount"),
        Kind(
            "announcement",
            "Announcement",
            "communication.Announcement",
            search=("title",),
            name=lambda obj: obj.title,
            detail=lambda obj: obj.get_status_display(),
            on_restore=_draft_again,
        ),
        Kind("message_template", "Message template", "communication.MessageTemplate"),
        Kind(
            "document",
            "Document",
            "documents.Document",
            search=("title", "filename"),
            name=lambda obj: obj.title,
            detail=_whose,
            related=("student", "staff"),
            on_purge=_drop_file,
        ),
        Kind("document_folder", "Library folder", "documents.Folder"),
    )
}


class BinError(Exception):
    """Why one item couldn't be restored or deleted (a sentence)."""


@dataclass
class Item:
    kind: Kind
    obj: models.Model
    linked: int = 0

    @property
    def id(self) -> str:
        return f"{self.kind.key}:{self.obj.public_id}"

    @property
    def name(self) -> str:
        return str(self.kind.name(self.obj))

    def as_dict(self, now: datetime) -> dict:
        removed_on = self.obj.deleted_at + timedelta(days=KEEP_DAYS)
        by = self.obj.deleted_by
        return {
            "id": self.id,
            "type": self.kind.key,
            "type_label": self.kind.label,
            "name": self.name,
            "detail": self.kind.detail(self.obj),
            "deleted_at": self.obj.deleted_at,
            "deleted_by": (by.full_name or by.email or "") if by else "",
            "removed_on": removed_on,
            "days_left": max((removed_on - now).days, 0),
            "linked": self.linked,
            "note": self.kind.note,
        }


@dataclass
class Outcome:
    done: list[str] = field(default_factory=list)
    failed: list[dict] = field(default_factory=list)

    def as_dict(self, verb: str) -> dict:
        return {verb: self.done, "failed": self.failed}


def _together(a: datetime | None, b: datetime | None) -> bool:
    return a is not None and b is not None and abs(a - b) <= TOGETHER


def _deleted(kind: Kind):
    found = (
        kind.model_class()
        .all_objects.filter(deleted_at__isnull=False)
        .select_related("deleted_by", *kind.related)
    )
    if kind.key == "role":  # KenteEdu support's hidden role (apps.support) is never "deleted"
        from apps.access.permissions import SUPPORT_ROLE

        found = found.exclude(key=SUPPORT_ROLE)
    return found


def _children(kind: Kind, obj) -> list[models.Model]:
    """Rows of child kinds deleted together with obj."""
    found = []
    for child_key, fk in kind.children:
        rows = (
            KINDS[child_key]
            .model_class()
            .all_objects.filter(
                **{fk: obj},
                deleted_at__gte=obj.deleted_at - TOGETHER,
                deleted_at__lte=obj.deleted_at + TOGETHER,
            )
        )
        found.extend(rows)
    return found


def items(*, search: str = "", kind: str = "") -> list[Item]:
    """Everything in the bin, newest deletion first."""
    chosen = [KINDS[kind]] if kind else list(KINDS.values())
    found: list[Item] = []
    for each in chosen:
        rows = _deleted(each)
        if search:
            match = models.Q()
            for name in each.search:
                match |= models.Q(**{f"{name}__icontains": search})
            rows = rows.filter(match)
        for obj in rows.order_by("-deleted_at")[:PER_KIND]:
            parent = getattr(obj, each.parent) if each.parent else None
            if parent is not None and _together(parent.deleted_at, obj.deleted_at):
                continue  # it comes back with its parent
            found.append(Item(each, obj, linked=len(_children(each, obj)) if each.children else 0))
    found.sort(key=lambda item: item.obj.deleted_at, reverse=True)
    return found


def counts() -> dict[str, int]:
    """The Type filter's counts (the whole bin)."""
    return {key: n for key, n in ((k, len(items(kind=k))) for k in KINDS) if n}


def find(item_id: str) -> Item:
    key, _, public_id = str(item_id).partition(":")
    kind = KINDS.get(key)
    if kind is None:
        raise BinError("That isn’t something the recycle bin keeps.")
    try:
        obj = _deleted(kind).filter(public_id=public_id).first()
    except Exception:  # not a UUID
        obj = None
    if obj is None:
        raise BinError("It’s no longer in the recycle bin.")
    return Item(kind, obj)


def _deleted_owner(obj) -> str | None:
    """A sentence if obj points at a record that is itself deleted (restore that first)."""
    for fk in obj._meta.concrete_fields:
        if not isinstance(fk, models.ForeignKey) or fk.null:  # optional links can wait
            continue
        target = fk.related_model
        if not issubclass(target, SoftDeleteModel):
            continue
        value = getattr(obj, fk.attname)
        if value is None:
            continue
        owner = target.all_objects.filter(pk=value).first()
        if owner is not None and owner.deleted_at is not None:
            parent = next((k for k in KINDS.values() if k.model_class() is target), None)
            if parent is not None:
                return f"Restore its {parent.label.lower()}, {parent.name(owner)}, first."
            return f"Its {target._meta.verbose_name}, {owner}, was deleted."
    return None


def restore(ids: list[str], *, by=None, request=None) -> Outcome:
    outcome = Outcome()
    for item_id in ids:
        try:
            item = find(item_id)
            problem = _deleted_owner(item.obj)
            if problem:
                raise BinError(problem)
            linked = _children(item.kind, item.obj)
            with atomic():
                for child in linked:
                    child.restore()
                item.obj.restore()
                if item.kind.on_restore:
                    item.kind.on_restore(item.obj)
                record_event(
                    "recycle_bin.restored",
                    actor=by,
                    target=item.obj,
                    summary=_summary(item, linked),
                    request=request,
                )
        except IntegrityError:
            outcome.failed.append(
                _failure(
                    item_id,
                    f"Something called {item.name} already exists. Rename or delete it first.",
                )
            )
        except BinError as error:
            outcome.failed.append(_failure(item_id, str(error)))
        else:
            outcome.done.append(item_id)
    return outcome


def _summary(item: Item, linked: list) -> str:
    text = f"{item.kind.label}: {item.name}"
    if linked:
        text += f" (and {len(linked)} linked record{'s' if len(linked) != 1 else ''})"
    return text[:300]


def _failure(item_id: str, message: str) -> dict:
    return {"id": item_id, "message": message}


def _still_used(obj) -> bool:
    """Would deleting obj for good take records that are still in use with it?"""
    collector = Collector(using=database_alias(), origin=obj)
    try:
        collector.collect([obj])
    except (ProtectedError, RestrictedError):
        return True
    for model, rows in collector.data.items():
        if issubclass(model, SoftDeleteModel) and any(r.deleted_at is None for r in rows):
            return True
    for queryset in collector.fast_deletes:
        if (
            issubclass(queryset.model, SoftDeleteModel)
            and queryset.filter(deleted_at__isnull=True).exists()
        ):
            return True
    return False


def purge(ids: list[str], *, by=None, actor_label: str = "", request=None) -> Outcome:
    outcome = Outcome()
    for item_id in ids:
        try:
            item = find(item_id)
            if _still_used(item.obj):
                raise BinError(
                    f"Other records still use {item.name}, so it can’t be deleted for good."
                )
            with atomic():
                record_event(  # first, while the record still has its id
                    "recycle_bin.purged",
                    actor=by,
                    actor_label=actor_label,
                    target=item.obj,
                    summary=_summary(item, _children(item.kind, item.obj)),
                    request=request,
                    metadata={"type": item.kind.key},
                )
                item.obj.hard_delete()
                if item.kind.on_purge is not None:
                    item.kind.on_purge(item.obj)
        except (IntegrityError, ProtectedError, RestrictedError):
            outcome.failed.append(
                _failure(item_id, "Other records still use it, so it can’t be deleted for good.")
            )
        except BinError as error:
            outcome.failed.append(_failure(item_id, str(error)))
        else:
            outcome.done.append(item_id)
    return outcome


def empty_old(now: datetime | None = None) -> int:
    """Delete for good what has been in the bin for KEEP_DAYS (the daily job)."""
    cutoff = (now or timezone.now()) - timedelta(days=KEEP_DAYS)
    old = []
    for kind in KINDS.values():
        for obj in _deleted(kind).filter(deleted_at__lt=cutoff).order_by("deleted_at"):
            parent = getattr(obj, kind.parent) if kind.parent else None
            if parent is not None and _together(parent.deleted_at, obj.deleted_at):
                continue  # goes with its parent
            old.append(Item(kind, obj).id)
    return len(purge(old, actor_label=SYSTEM).done) if old else 0

"""Lesson notes: writing, submitting and reviewing a teacher's weekly notes, the reviewers'
week overview, and the reminder on the day notes are due.

Who does what:
- A subject teacher writes notes for the subjects and classes they teach, submits them
  before the week starts (Settings: the due day, Friday by default), and can copy a note
  to another week. Drafts are private to them.
- Reviewers: the head of the subject's department, and whole-school staff whose role can
  edit lesson notes (the head teacher, other admins). Either approves or sends it back with
  a comment. Nobody reviews their own note.
"""

from dataclasses import dataclass
from datetime import date, timedelta

from django.db.models import Q
from django.utils import timezone

from apps.academics.models import ClassSubject, Department, SchoolClass, Subject, Term
from apps.audit.services import record_event
from apps.core.errors import ApiError, Conflict
from apps.tenancy.context import atomic

from .models import LessonNote, LessonNoteSettings

TEXT_FIELDS = (
    "strand",
    "sub_strand",
    "content_standard",
    "indicators",
    "performance_indicators",
    "core_competencies",
    "key_words",
    "materials",
    "references",
    "subject_notes",
)
LESSON_KEYS = ("date", "duration", "starter", "main", "reflection", "assessment")
MAX_LESSONS = 10
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def short(day: date) -> str:
    """ "7 Dec" (strftime's %-d doesn't work on Windows)."""
    return f"{day.day} {day:%b}"


def denied(message: str) -> ApiError:
    return ApiError(message, code="permission_denied", status=403)


# --- weeks ------------------------------------------------------------------------------------


def monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def week_number(term: Term, week_starting: date) -> int:
    return (week_starting - monday(term.starts_on)).days // 7 + 1


def in_break(term: Term, week_starting: date) -> bool:
    """The whole Monday–Friday is inside the mid-term break."""
    if not term.break_starts_on or not term.break_ends_on:
        return False
    return (
        term.break_starts_on <= week_starting
        and week_starting + timedelta(days=4) <= term.break_ends_on
    )


def weeks(term: Term) -> list[dict]:
    found, day = [], monday(term.starts_on)
    while day <= term.ends_on:
        number = week_number(term, day)
        found.append(
            {
                "starts_on": day,
                "number": number,
                "label": f"Week {number} · {short(day)}",
                "is_break": in_break(term, day),
            }
        )
        day += timedelta(days=7)
    return found


def term_of(week_starting: date) -> Term | None:
    """The term this teaching week falls in (any of its Monday–Friday)."""
    return (
        Term.objects.select_related("year")
        .filter(starts_on__lte=week_starting + timedelta(days=4), ends_on__gte=week_starting)
        .order_by("starts_on")
        .first()
    )


def due_date(week_starting: date, settings: LessonNoteSettings | None = None) -> date:
    """The due day of the week before (Friday by default)."""
    settings = settings or LessonNoteSettings.current()
    return week_starting - timedelta(days=7) + timedelta(days=settings.due_weekday)


# --- who sees and reviews ------------------------------------------------------------------------


def _actions(account) -> list[str]:
    return account.permission_map().get("lesson_notes", [])


def reviews_everything(account) -> bool:
    return (account.role.data_scope == "all" or account.role.is_system) and "edit" in _actions(
        account
    )


def headed(account) -> list[int]:
    return list(Department.objects.filter(head=account).values_list("pk", flat=True))


def is_reviewer(account) -> bool:
    return reviews_everything(account) or bool(headed(account))


def visible(account):
    """The notes this person may open: their own, plus (not drafts) the ones they review or,
    for whole-school staff, every note."""
    queryset = LessonNote.objects.select_related(
        "term", "subject__department", "teacher__user", "reviewed_by"
    ).prefetch_related("classes__level")
    mine = Q(teacher=account)
    shared = ~Q(status=LessonNote.Status.DRAFT)
    if account.role.data_scope == "all" or account.role.is_system:
        return queryset.filter(mine | shared)
    departments = headed(account)
    if departments:
        return queryset.filter(mine | (shared & Q(subject__department__in=departments)))
    return queryset.filter(mine)


def can_review(account, note: LessonNote) -> bool:
    if note.teacher_id == account.pk:
        return False
    if reviews_everything(account):
        return True
    return note.subject.department_id is not None and note.subject.department_id in headed(account)


def reviewers(note: LessonNote) -> list:
    """Who's told a note is waiting: the department head, else the whole-school reviewers."""
    from apps.communication.services import notify as notifier

    head = note.subject.department.head if note.subject.department_id else None
    if head is not None and head.pk != note.teacher_id and head.status == head.Status.ACTIVE:
        return [head]
    return [
        a
        for a in notifier.staff_with("lesson_notes", "edit", whole_school=True)
        if a.pk != note.teacher_id
    ]


# --- what a teacher teaches ---------------------------------------------------------------------


def teaching(account) -> list[dict]:
    """[{subject, classes}] the person teaches as subject teacher: what a note can be for."""
    rows = (
        ClassSubject.objects.filter(teacher__account=account, school_class__deleted_at__isnull=True)
        .select_related("subject", "school_class__level")
        .order_by("subject__name", "school_class__level__position", "school_class__section")
    )
    found: dict[int, dict] = {}
    for row in rows:
        entry = found.setdefault(row.subject_id, {"subject": row.subject, "classes": []})
        entry["classes"].append(row.school_class)
    return list(found.values())


# --- checks --------------------------------------------------------------------------------------


def _clean_lessons(value, week_starting: date) -> list[dict]:
    if not isinstance(value, list):
        raise ApiError("Lessons must be a list.", code="invalid", extra={"lessons": ["Invalid."]})
    if len(value) > MAX_LESSONS:
        raise ApiError(
            f"A week’s note holds up to {MAX_LESSONS} lessons.",
            code="invalid",
            extra={"lessons": [f"Up to {MAX_LESSONS} lessons."]},
        )
    cleaned = []
    for index, item in enumerate(value, start=1):
        if not isinstance(item, dict):
            raise ApiError("Each lesson must be an object.", code="invalid")
        lesson = {key: str(item.get(key) or "").strip()[:4000] for key in LESSON_KEYS}
        lesson["duration"] = lesson["duration"][:60]
        if lesson["date"]:
            try:
                day = date.fromisoformat(lesson["date"])
            except ValueError:
                day = None
            if day is None or not week_starting <= day <= week_starting + timedelta(days=6):
                raise ApiError(
                    f"Lesson {index}’s day isn’t in the week of {short(week_starting)}.",
                    code="invalid",
                    extra={"lessons": [f"Lesson {index}: choose a day in that week."]},
                )
        cleaned.append(lesson)
    return cleaned


def _check(account, term: Term, data: dict, *, note: LessonNote | None = None) -> dict:
    """Validated values: the week, subject and classes the person teaches, the lessons."""
    week_starting = data.get("week_starting", note.week_starting if note else None)
    if week_starting is None:
        raise ApiError(
            "Choose the week.", code="invalid", extra={"week_starting": ["Choose the week."]}
        )
    week_starting = monday(week_starting)
    if not monday(term.starts_on) <= week_starting <= term.ends_on:
        raise ApiError(
            f"That week isn’t in {term.name}.",
            code="invalid",
            extra={"week_starting": [f"Choose a week in {term.name}."]},
        )
    subject: Subject | None = data.get("subject", note.subject if note else None)
    if subject is None:
        raise ApiError(
            "Choose the subject.", code="invalid", extra={"subject": ["Choose the subject."]}
        )
    classes: list[SchoolClass] = list(
        data["classes"] if "classes" in data else (note.classes.all() if note else [])
    )
    if not classes:
        raise ApiError(
            "Choose at least one class.",
            code="invalid",
            extra={"classes": ["Choose at least one class."]},
        )
    taught = {
        c.pk
        for entry in teaching(account)
        if entry["subject"].pk == subject.pk
        for c in entry["classes"]
    }
    others = [c.name for c in classes if c.pk not in taught]
    if others:
        raise denied(f"You don’t teach {subject.name} in {', '.join(others)}.")
    clash = (
        LessonNote.objects.filter(
            teacher=account,
            subject=subject,
            week_starting=week_starting,
            classes__in=classes,
        )
        .exclude(pk=note.pk if note else None)
        .distinct()
        .first()
    )
    if clash is not None:
        raise Conflict(
            f"You already have a {subject.name} note for that week for some of these "
            "classes. Open it instead.",
            code="duplicate",
            extra={"id": str(clash.public_id)},
        )
    values = {key: str(data[key]).strip() for key in TEXT_FIELDS if key in data}
    if "lessons" in data:
        values["lessons"] = _clean_lessons(data["lessons"], week_starting)
    elif note is not None and week_starting != note.week_starting:
        # Moved to another week: the old days no longer fit.
        values["lessons"] = [{**lesson, "date": ""} for lesson in note.lessons]
    return {"week_starting": week_starting, "subject": subject, "classes": classes, **values}


def _own_and_editable(account, note: LessonNote) -> None:
    if note.teacher_id != account.pk:
        raise denied("Only the teacher who wrote this note can change it.")
    if note.status in (LessonNote.Status.SUBMITTED, LessonNote.Status.APPROVED):
        raise Conflict(
            "This note is submitted. It can be changed again if the reviewer sends it back.",
            code="note_locked",
        )


# --- writing -------------------------------------------------------------------------------------


def create(account, term: Term, data: dict, *, request=None) -> LessonNote:
    values = _check(account, term, data)
    classes = values.pop("classes")
    with atomic():
        note = LessonNote.objects.create(term=term, teacher=account, **values)
        note.classes.set(classes)
        record_event(
            "lesson_notes.created",
            actor=account.user,
            target=note,
            summary=f"{note.subject.name} · week {week_number(term, note.week_starting)}",
            request=request,
        )
    return note


def update(account, note: LessonNote, data: dict, *, request=None) -> LessonNote:
    _own_and_editable(account, note)
    term = note.term
    if "week_starting" in data:
        term = term_of(monday(data["week_starting"])) or note.term
    values = _check(account, term, data, note=note)
    classes = values.pop("classes")
    with atomic():
        note.term = term
        for key, value in values.items():
            setattr(note, key, value)
        note.save()
        note.classes.set(classes)
        record_event(
            "lesson_notes.updated",
            actor=account.user,
            target=note,
            summary=str(note),
            request=request,
        )
    return note


def delete(account, note: LessonNote, *, request=None) -> None:
    if note.teacher_id != account.pk:
        raise denied("Only the teacher who wrote this note can delete it.")
    if note.status != LessonNote.Status.DRAFT:
        raise Conflict(
            "Only drafts can be deleted. A note that has been submitted stays on record.",
            code="not_a_draft",
        )
    with atomic():
        note.delete(by=account.user)
        record_event(
            "lesson_notes.deleted",
            actor=account.user,
            target=note,
            summary=str(note),
            request=request,
        )


def copy(account, note: LessonNote, week_starting: date, *, request=None) -> LessonNote:
    """A new draft for another week with the same content (days cleared)."""
    if note.teacher_id != account.pk:
        raise denied("You can copy your own notes.")
    week_starting = monday(week_starting)
    term = term_of(week_starting)
    if term is None:
        raise ApiError(
            "That week isn’t in a term.",
            code="invalid",
            extra={"week_starting": ["Choose a week in a term."]},
        )
    data = {key: getattr(note, key) for key in TEXT_FIELDS}
    data.update(
        week_starting=week_starting,
        subject=note.subject,
        classes=list(note.classes.all()),
        lessons=[{**lesson, "date": ""} for lesson in note.lessons],
    )
    return create(account, term, data, request=request)


# --- submitting and reviewing --------------------------------------------------------------------


def missing_for_submit(note: LessonNote) -> dict:
    """What a note needs before it goes for review (field → message)."""
    problems = {}
    if not note.strand.strip():
        problems["strand"] = "Add the strand."
    if not note.content_standard.strip():
        problems["content_standard"] = "Add the content standard."
    if not note.indicators.strip():
        problems["indicators"] = "Add the learning indicators."
    if not any(lesson.get("main", "").strip() for lesson in note.lessons):
        problems["lessons"] = "Add at least one lesson with its new learning (phase 2)."
    return problems


def submit(account, note: LessonNote, *, school=None, now=None, request=None) -> LessonNote:
    _own_and_editable(account, note)
    problems = missing_for_submit(note)
    if problems:
        raise ApiError(
            "This note isn’t ready to submit yet.",
            code="incomplete",
            extra={key: [message] for key, message in problems.items()},
        )
    now = now or timezone.now()
    with atomic():
        note.status = LessonNote.Status.SUBMITTED
        note.submitted_at = now
        note.submitted_late = timezone.localtime(now).date() > due_date(note.week_starting)
        note.save(update_fields=["status", "submitted_at", "submitted_late", "updated_at"])
        record_event(
            "lesson_notes.submitted",
            actor=account.user,
            target=note,
            summary=str(note) + (" · late" if note.submitted_late else ""),
            request=request,
        )
    if school is not None:
        _tell_reviewers(school, note, account)
    return note


def _review(account, note: LessonNote, allowed: tuple[str, ...]) -> None:
    if not can_review(account, note):
        if note.teacher_id == account.pk:
            raise denied("Someone else reviews your own lesson notes.")
        raise denied(
            f"Only the head of {note.subject.name}’s department or an admin reviews this note."
        )
    if note.status not in allowed:
        raise Conflict("This note isn’t waiting for review.", code="not_submitted")


def approve(account, note: LessonNote, comment: str = "", *, school=None, request=None):
    _review(account, note, (LessonNote.Status.SUBMITTED,))
    with atomic():
        note.status = LessonNote.Status.APPROVED
        note.reviewed_at = timezone.now()
        note.reviewed_by = account.user
        note.review_comment = comment.strip()
        note.save(
            update_fields=["status", "reviewed_at", "reviewed_by", "review_comment", "updated_at"]
        )
        record_event(
            "lesson_notes.approved",
            actor=account.user,
            target=note,
            summary=str(note),
            request=request,
        )
    if school is not None:
        _tell_teacher(school, note, approved=True)
    return note


def send_back(account, note: LessonNote, comment: str, *, school=None, request=None):
    _review(account, note, (LessonNote.Status.SUBMITTED, LessonNote.Status.APPROVED))
    if not comment.strip():
        raise ApiError(
            "Say what to change.",
            code="invalid",
            extra={"comment": ["Say what the teacher should change."]},
        )
    with atomic():
        note.status = LessonNote.Status.RETURNED
        note.reviewed_at = timezone.now()
        note.reviewed_by = account.user
        note.review_comment = comment.strip()
        note.save(
            update_fields=["status", "reviewed_at", "reviewed_by", "review_comment", "updated_at"]
        )
        record_event(
            "lesson_notes.returned",
            actor=account.user,
            target=note,
            summary=f"{note} · {note.review_comment[:120]}",
            request=request,
        )
    if school is not None:
        _tell_teacher(school, note, approved=False)
    return note


def _classes_label(note: LessonNote) -> str:
    return ", ".join(c.name for c in note.classes.all())


def _tell_reviewers(school, note: LessonNote, account) -> None:
    from apps.communication.services import notify as notifier
    from apps.notifications.events import LESSON_NOTE_SUBMITTED

    notifier.notify(
        school,
        LESSON_NOTE_SUBMITTED,
        accounts=reviewers(note),
        title=f"Lesson note to review · {note.subject.name}, {_classes_label(note)}",
        body=f"{account.user.full_name} · week of {short(note.week_starting)}"
        + (" · submitted late" if note.submitted_late else ""),
        link=f"/lesson-notes/{note.public_id}",
        action_label="Review",
        dedupe=f"note_submitted:{note.public_id}:{note.submitted_at.isoformat()}",
    )


def _tell_teacher(school, note: LessonNote, *, approved: bool) -> None:
    from apps.communication.services import notify as notifier
    from apps.notifications.events import LESSON_NOTE_REVIEWED

    reviewer = note.reviewed_by.full_name if note.reviewed_by else "The school"
    notifier.notify(
        school,
        LESSON_NOTE_REVIEWED,
        accounts=[note.teacher],
        title=(
            f"Lesson note approved · {note.subject.name}"
            if approved
            else f"Lesson note sent back · {note.subject.name}"
        ),
        body=f"{reviewer}: {note.review_comment}" if note.review_comment else reviewer,
        link=f"/lesson-notes/{note.public_id}",
        action_label="Open",
        dedupe=f"note_reviewed:{note.public_id}:{note.reviewed_at.isoformat()}",
    )


# --- the reviewers' week overview ----------------------------------------------------------------

RANK = {
    LessonNote.Status.APPROVED: 4,
    LessonNote.Status.SUBMITTED: 3,
    LessonNote.Status.RETURNED: 2,
    LessonNote.Status.DRAFT: 1,
}


@dataclass
class Coverage:
    teacher: object
    subject: Subject
    classes: list
    note: LessonNote | None = None


def overview(account, week_starting: date) -> list[Coverage]:
    """Every teacher–subject the person reviews, with the week's note (or none yet). Drafts
    count as not submitted: reviewers don't open them."""
    rows = ClassSubject.objects.filter(
        teacher__account__isnull=False, school_class__deleted_at__isnull=True
    ).select_related("teacher__account__user", "subject", "school_class__level")
    if not reviews_everything(account):
        rows = rows.filter(subject__department__in=headed(account))
    groups: dict[tuple, Coverage] = {}
    for row in rows.order_by(
        "subject__name", "teacher__last_name", "school_class__level__position"
    ):
        key = (row.teacher.account_id, row.subject_id)
        entry = groups.setdefault(key, Coverage(row.teacher, row.subject, []))
        entry.classes.append(row.school_class)
    notes = LessonNote.objects.filter(week_starting=week_starting).prefetch_related("classes")
    for note in notes:
        entry = groups.get((note.teacher_id, note.subject_id))
        if entry is None:
            continue
        if entry.note is None or RANK[note.status] > RANK[entry.note.status]:
            entry.note = note
    return list(groups.values())


# --- the reminder ------------------------------------------------------------------------------


def due_reminders(school, today: date | None = None) -> int:
    """On the due day, remind each teacher of the subjects with no note submitted yet for
    next week. Returns how many teachers were reminded."""
    from apps.communication.services import notify as notifier
    from apps.notifications.events import LESSON_NOTES_DUE

    settings = LessonNoteSettings.current()
    today = today or timezone.localdate()
    if not settings.reminders or today.weekday() != settings.due_weekday:
        return 0
    week = monday(today) + timedelta(days=7)  # notes are due the week before
    term = term_of(week)
    if term is None or term.closed_at is not None or in_break(term, week):
        return 0
    done = set(
        LessonNote.objects.filter(
            week_starting=week,
            status__in=[LessonNote.Status.SUBMITTED, LessonNote.Status.APPROVED],
        ).values_list("teacher_id", "subject_id")
    )
    missing: dict[int, list[str]] = {}
    accounts = {}
    rows = ClassSubject.objects.filter(
        teacher__account__isnull=False, school_class__deleted_at__isnull=True
    ).select_related("teacher__account__user", "teacher__account__role", "subject")
    for row in rows.order_by("subject__name"):
        account = row.teacher.account
        if (account.pk, row.subject_id) in done:
            continue
        if "create" not in account.permission_map().get("lesson_notes", []):
            continue
        names = missing.setdefault(account.pk, [])
        if row.subject.name not in names:
            names.append(row.subject.name)
        accounts[account.pk] = account
    for pk, names in missing.items():
        notifier.notify(
            school,
            LESSON_NOTES_DUE,
            accounts=[accounts[pk]],
            title="Lesson notes due today",
            body=f"{', '.join(names)} · week {week_number(term, week)} ({short(week)})",
            link="/lesson-notes",
            action_label="Write notes",
            dedupe=f"notes_due:{pk}:{week.isoformat()}",
            email=(
                "Lesson notes due today",
                f"Your lesson notes for week {week_number(term, week)} (from {short(week)}) "
                f"are due today: {', '.join(names)}. Write and submit them in the app under "
                "Lesson notes.",
            ),
        )
    return len(missing)

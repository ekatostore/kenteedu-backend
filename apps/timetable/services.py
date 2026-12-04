"""The timetable builder (screen 06/04), the school day, and the timetables people read
(class view, teacher view, today's lessons on the teacher dashboard)."""

from datetime import date, datetime

from django.db.models import Prefetch
from django.utils import timezone

from apps.academics.models import ClassSubject, SchoolClass, Term
from apps.academics.services.years import current_year
from apps.audit.services import record_event
from apps.core.errors import ApiError, Conflict, NotFoundError
from apps.tenancy.context import atomic

from . import rules
from .models import Lesson, Period, SchoolDay, Timetable

LIVE = (Timetable.Status.DRAFT, Timetable.Status.PUBLISHED)


# --- the school day -----------------------------------------------------------------------------


def school_day() -> tuple[SchoolDay, list[Period]]:
    day = SchoolDay.load()
    return day, list(Period.objects.all())


def save_school_day(
    days: list[int], periods: list[dict], *, confirm: bool = False, by=None, request=None
) -> tuple[SchoolDay, list[Period]]:
    """Replace the school day. periods: [{id?, starts_at, ends_at, kind, label}] in order.
    Lessons in a removed day or period (or one that's no longer a lesson) are removed too,
    so that needs confirm=True when there are any."""
    problems = rules.check_day(
        [
            rules.PeriodInput(
                p["starts_at"], p["ends_at"], p.get("kind", rules.LESSON), p.get("label", "")
            )
            for p in periods
        ],
        days,
    )
    if problems:
        raise ApiError(problems[0], code="invalid_school_day", extra={"problems": problems})
    record, current = school_day()
    by_id = {p.public_id: p for p in current}
    kept_ids = {p["id"] for p in periods if p.get("id")}
    unknown = kept_ids - set(by_id)
    if unknown:
        raise ApiError(
            "One of the periods doesn’t exist any more. Reload and try again.",
            code="stale_school_day",
        )
    lost_periods = [p for p in current if p.public_id not in kept_ids]
    lost_periods += [
        by_id[p["id"]]
        for p in periods
        if p.get("id") and p.get("kind", rules.LESSON) != rules.LESSON
    ]
    affected = Lesson.objects.filter(period__in=lost_periods) | Lesson.objects.exclude(day__in=days)
    count = affected.count()
    if count and not confirm:
        raise Conflict(
            f"{count} lesson{'s are' if count != 1 else ' is'} in the periods or days you "
            "removed. Save again to remove them.",
            code="lessons_affected",
            extra={"lessons": count},
        )
    with atomic():
        affected.delete()
        Period.objects.filter(
            pk__in=[p.pk for p in current if p.public_id not in kept_ids]
        ).delete()
        for position, item in enumerate(periods):
            values = {
                "position": position,
                "starts_at": item["starts_at"],
                "ends_at": item["ends_at"],
                "kind": item.get("kind", rules.LESSON),
                "label": item.get("label", ""),
            }
            if item.get("id"):
                Period.objects.filter(public_id=item["id"]).update(**values)
            else:
                Period.objects.create(**values)
        record.days = sorted(days)
        record.save()
        record_event(
            "timetable.school_day_saved",
            actor=by,
            summary=f"{len(days)} days · {len(periods)} periods"
            + (f" · {count} lessons removed" if count else ""),
            request=request,
        )
    return school_day()


# --- which term, which timetable ---------------------------------------------------------------


def term_for(term_id=None, today: date | None = None) -> Term:
    if term_id:
        term = Term.objects.select_related("year").filter(public_id=term_id).first()
        if term is None:
            raise NotFoundError("We couldn’t find that term.")
        return term
    year = current_year()
    if year is None:
        raise ApiError(
            "Set the current academic year first (Academic setup).", code="no_current_year"
        )
    today = today or timezone.localdate()
    terms = list(year.terms.all())
    term = next((t for t in terms if t.starts_on <= today <= t.ends_on), None)
    term = (
        term
        or next((t for t in terms if t.starts_on > today), None)
        or (terms[-1] if terms else None)
    )
    if term is None:
        raise ApiError("The current year has no terms.", code="no_terms")
    return term


def _with_lessons(queryset):
    return queryset.select_related("school_class__level", "term__year").prefetch_related(
        Prefetch(
            "lessons",
            queryset=Lesson.objects.select_related(
                "period", "assignment__subject", "assignment__teacher"
            ),
        )
    )


def current(school_class: SchoolClass, term: Term) -> Timetable | None:
    """The one being worked on: the draft if there is one, else the published one."""
    found = {
        t.status: t
        for t in _with_lessons(
            Timetable.objects.filter(school_class=school_class, term=term, status__in=LIVE)
        )
    }
    return found.get(Timetable.Status.DRAFT) or found.get(Timetable.Status.PUBLISHED)


def published(school_class: SchoolClass, term: Term) -> Timetable | None:
    return _with_lessons(
        Timetable.objects.filter(
            school_class=school_class, term=term, status=Timetable.Status.PUBLISHED
        )
    ).first()


def draft_for(school_class: SchoolClass, term: Term, *, by=None) -> Timetable:
    """The draft to edit: the existing one, a copy of the published one (next version), or a
    new empty one."""
    with atomic():
        draft = (
            Timetable.objects.select_for_update()
            .filter(school_class=school_class, term=term, status=Timetable.Status.DRAFT)
            .first()
        )
        if draft is not None:
            return draft
        latest = (
            Timetable.all_objects.filter(school_class=school_class, term=term)
            .order_by("-version")
            .first()
        )
        draft = Timetable.objects.create(
            school_class=school_class, term=term, version=(latest.version + 1) if latest else 1
        )
        source = published(school_class, term)
        if source is not None:
            Lesson.objects.bulk_create(
                [
                    Lesson(
                        timetable=draft,
                        day=x.day,
                        period=x.period,
                        assignment=x.assignment,
                        room=x.room,
                    )
                    for x in source.lessons.all()
                ]
            )
        return draft


def _others(timetable: Timetable) -> list[int]:
    """The other classes' current timetables for the term (drafts before published)."""
    rows = (
        Timetable.objects.filter(term=timetable.term, status__in=LIVE)
        .exclude(school_class=timetable.school_class)
        .values_list("id", "school_class_id", "status")
    )
    chosen: dict[int, tuple[int, str]] = {}
    for pk, class_id, status in rows:
        if class_id not in chosen or status == Timetable.Status.DRAFT:
            chosen[class_id] = (pk, status)
    return [pk for pk, _ in chosen.values()]


def needs(school_class: SchoolClass) -> list[ClassSubject]:
    return list(
        ClassSubject.objects.select_related("subject", "teacher")
        .filter(school_class=school_class, subject__deleted_at__isnull=True)
        .order_by("subject__name")
    )


# --- checks -------------------------------------------------------------------------------------


def _teacher_clash(timetable, day, period, teacher_id, *, ignore=()):
    if teacher_id is None:
        return None
    return (
        Lesson.objects.select_related("timetable__school_class__level")
        .filter(
            timetable_id__in=_others(timetable),
            day=day,
            period=period,
            assignment__teacher_id=teacher_id,
        )
        .exclude(pk__in=ignore)
        .first()
    )


def _room_clash(timetable, day, period, room):
    if not room:
        return None
    return (
        Lesson.objects.select_related("timetable__school_class__level")
        .filter(timetable_id__in=_others(timetable), day=day, period=period, room__iexact=room)
        .first()
    )


def _check_slot(timetable: Timetable, day: int, period: Period) -> None:
    days = SchoolDay.load().days
    if day not in days:
        raise ApiError(f"{rules.DAY_NAMES[day]} isn’t a school day.", code="not_a_school_day")
    if period.kind != rules.LESSON:
        raise ApiError(
            f"{period.label or period.get_kind_display()} isn’t a lesson period.",
            code="not_a_lesson_period",
        )


def _check_teacher(timetable, day, period, assignment, room) -> None:
    clash = _teacher_clash(timetable, day, period, assignment.teacher_id)
    if clash is not None:
        raise Conflict(
            f"{assignment.teacher.full_name} already teaches "
            f"{clash.timetable.school_class.name} then.",
            code="teacher_busy",
            extra={"school_class": clash.timetable.school_class.name},
        )
    clash = _room_clash(timetable, day, period, room)
    if clash is not None:
        raise Conflict(
            f"{room} is used by {clash.timetable.school_class.name} then.",
            code="room_busy",
            extra={"school_class": clash.timetable.school_class.name},
        )


def _editable(timetable: Timetable) -> None:
    if timetable.status != Timetable.Status.DRAFT:
        raise Conflict(
            "Only a draft can be changed. Open the timetable for editing first.", code="not_a_draft"
        )


# --- editing ------------------------------------------------------------------------------------


def place(
    timetable: Timetable,
    *,
    day: int,
    period: Period,
    assignment: ClassSubject,
    room: str = "",
    by=None,
) -> Lesson:
    _editable(timetable)
    if assignment.school_class_id != timetable.school_class_id:
        raise ApiError("That subject isn’t taught in this class.", code="wrong_class")
    _check_slot(timetable, day, period)
    with atomic():
        if Lesson.objects.filter(timetable=timetable, day=day, period=period).exists():
            raise Conflict(
                "There’s already a lesson then. Move or remove it first.", code="slot_taken"
            )
        placed = Lesson.objects.filter(timetable=timetable, assignment=assignment).count()
        if placed >= assignment.periods_per_week:
            raise Conflict(
                f"{assignment.subject.name} already has its {assignment.periods_per_week} "
                "lessons this week. Change its periods per week to add more.",
                code="too_many_lessons",
            )
        _check_teacher(timetable, day, period, assignment, room)
        lesson = Lesson.objects.create(
            timetable=timetable, day=day, period=period, assignment=assignment, room=room.strip()
        )
        _touch(timetable)
    return lesson


def move(lesson: Lesson, *, day: int, period: Period, room: str | None = None) -> Lesson:
    """Drag a lesson somewhere else. Onto another lesson of the class: they swap."""
    timetable = lesson.timetable
    _editable(timetable)
    _check_slot(timetable, day, period)
    room = lesson.room if room is None else room.strip()
    with atomic():
        other = (
            Lesson.objects.select_related("assignment__teacher", "period")
            .filter(timetable=timetable, day=day, period=period)
            .exclude(pk=lesson.pk)
            .first()
        )
        _check_teacher(timetable, day, period, lesson.assignment, room)
        if other is not None:
            _check_teacher(timetable, lesson.day, lesson.period, other.assignment, other.room)
            old_day, old_period = lesson.day, lesson.period
            # Free the target slot first: (timetable, day, period) is unique.
            Lesson.objects.filter(pk=other.pk).update(day=7)  # nowhere, for a moment
            Lesson.objects.filter(pk=lesson.pk).update(day=day, period=period, room=room)
            Lesson.objects.filter(pk=other.pk).update(day=old_day, period=old_period)
        else:
            Lesson.objects.filter(pk=lesson.pk).update(day=day, period=period, room=room)
        _touch(timetable)
    lesson.refresh_from_db()
    return lesson


def remove(lesson: Lesson) -> None:
    _editable(lesson.timetable)
    with atomic():
        lesson.delete()
        _touch(lesson.timetable)


def clear(timetable: Timetable) -> None:
    _editable(timetable)
    with atomic():
        timetable.lessons.all().delete()
        _touch(timetable)


def _touch(timetable: Timetable) -> None:
    Timetable.objects.filter(pk=timetable.pk).update(updated_at=timezone.now())


def _week(timetable: Timetable) -> tuple[rules.Week, list[rules.Need]]:
    days = SchoolDay.load().days
    lesson_periods = list(Period.objects.filter(kind=rules.LESSON))
    slots = [(d, p.pk) for d in days for p in lesson_periods]
    placed = {(x.day, x.period_id): x.assignment_id for x in timetable.lessons.all()}
    busy = {
        (teacher, day, period)
        for teacher, day, period in Lesson.objects.filter(
            timetable_id__in=_others(timetable), assignment__teacher__isnull=False
        ).values_list("assignment__teacher_id", "day", "period_id")
    }
    class_needs = [
        rules.Need(a.pk, a.subject.name, a.teacher_id, a.periods_per_week)
        for a in needs(timetable.school_class)
    ]
    return rules.Week(slots=slots, placed=placed, teacher_busy=busy), class_needs


def auto_fill(timetable: Timetable, *, by=None, request=None) -> dict:
    """ "Auto-fill timetable": fills the free slots with the unscheduled lessons."""
    _editable(timetable)
    with atomic():
        week, class_needs = _week(timetable)
        result = rules.auto_fill(class_needs, week)
        periods = {p.pk: p for p in Period.objects.all()}
        Lesson.objects.bulk_create(
            [
                Lesson(timetable=timetable, day=day, period=periods[period], assignment_id=a)
                for day, period, a in result["placed"]
            ]
        )
        _touch(timetable)
        record_event(
            "timetable.auto_filled",
            actor=by,
            target=timetable,
            summary=f"{timetable.school_class.name}: {len(result['placed'])} lessons "
            f"placed, {sum(result['left'].values())} left",
            request=request,
        )
    return {"placed": len(result["placed"]), "left": sum(result["left"].values())}


def problems(timetable: Timetable) -> dict:
    """The "Lessons" panel: conflicts and the unscheduled lessons."""
    lessons = list(timetable.lessons.all())
    elsewhere = {
        (teacher, day, period): class_name
        for teacher, day, period, class_name in (
            (row[0], row[1], row[2], f"{row[3]}{'' if len(row[4]) <= 2 else ' '}{row[4]}")
            for row in Lesson.objects.filter(
                timetable_id__in=_others(timetable), assignment__teacher__isnull=False
            ).values_list(
                "assignment__teacher_id",
                "day",
                "period_id",
                "timetable__school_class__level__name",
                "timetable__school_class__section",
            )
        )
    }
    conflicts = []
    for lesson in lessons:
        teacher = lesson.assignment.teacher
        where = f"{lesson.assignment.subject.name} on {rules.DAY_NAMES[lesson.day]}"
        slot = {"lesson": lesson.pk, "day": lesson.day, "period": str(lesson.period.public_id)}
        if teacher is None:
            conflicts.append({**slot, "kind": "no_teacher", "message": f"{where} has no teacher."})
            continue
        if teacher.status != "active":
            conflicts.append(
                {
                    **slot,
                    "kind": "teacher_away",
                    "message": f"{where}: {teacher.full_name} is "
                    f"{teacher.get_status_display().lower()}.",
                }
            )
        other_class = elsewhere.get((teacher.pk, lesson.day, lesson.period_id))
        if other_class is not None:
            conflicts.append(
                {
                    **slot,
                    "kind": "teacher_busy",
                    "message": f"{where}: {teacher.full_name} also teaches {other_class} then.",
                }
            )
    class_needs = needs(timetable.school_class)
    left = rules.unscheduled(
        [rules.Need(a.pk, a.subject.name, a.teacher_id, a.periods_per_week) for a in class_needs],
        {(x.day, x.period_id): x.assignment_id for x in lessons},
    )
    by_id = {a.pk: a for a in class_needs}
    return {
        "conflicts": conflicts,
        "unscheduled": [
            {
                "assignment": a,
                "subject": by_id[a].subject.name,
                "code": by_id[a].subject.code,
                "teacher": by_id[a].teacher.full_name if by_id[a].teacher else None,
                "count": n,
            }
            for a, n in left.items()
        ],
    }


def publish(timetable: Timetable, *, by=None, request=None) -> Timetable:
    """Publishing replaces the published version. A teacher double-booked blocks it; a lesson
    with no teacher is only a warning."""
    _editable(timetable)
    clashes = [c for c in problems(timetable)["conflicts"] if c["kind"] == "teacher_busy"]
    if clashes:
        raise Conflict(
            clashes[0]["message"] + " Fix the clashes before publishing.",
            code="has_clashes",
            extra={"clashes": len(clashes)},
        )
    with atomic():
        Timetable.objects.filter(
            school_class=timetable.school_class,
            term=timetable.term,
            status=Timetable.Status.PUBLISHED,
        ).update(status=Timetable.Status.ARCHIVED)
        timetable.status = Timetable.Status.PUBLISHED
        timetable.published_at = timezone.now()
        timetable.published_by = by
        timetable.save()
        record_event(
            "timetable.published",
            actor=by,
            target=timetable,
            summary=f"{timetable.school_class.name} · {timetable.term.name} · "
            f"version {timetable.version}",
            request=request,
        )
    return timetable


def discard(timetable: Timetable, *, by=None, request=None) -> None:
    """Throw away a draft (the published version, if any, stays)."""
    _editable(timetable)
    with atomic():
        timetable.lessons.all().delete()
        timetable.delete(by=by)
        record_event(
            "timetable.draft_discarded",
            actor=by,
            target=timetable,
            summary=f"{timetable.school_class.name} · version {timetable.version}",
            request=request,
        )


# --- reading ------------------------------------------------------------------------------------


def teacher_lessons(staff, term: Term, *, include_drafts: bool = False):
    """A teacher's week (teacher view). Published timetables only, unless editing."""
    if include_drafts:
        ids = []
        for school_class in SchoolClass.objects.filter(
            timetables__term=term, timetables__lessons__assignment__teacher=staff
        ).distinct():
            found = current(school_class, term)
            if found is not None:
                ids.append(found.pk)
        queryset = Lesson.objects.filter(timetable_id__in=ids)
    else:
        queryset = Lesson.objects.filter(
            timetable__term=term, timetable__status=Timetable.Status.PUBLISHED
        )
    return queryset.filter(assignment__teacher=staff).select_related(
        "period", "assignment__subject", "assignment__teacher", "timetable__school_class__level"
    )


def today(staff, *, now: datetime | None = None) -> dict:
    """ "Today's lessons" on the teacher dashboard, with now / upcoming / done."""
    now = timezone.localtime(now) if now else timezone.localtime()
    try:
        term = term_for(today=now.date())
    except ApiError:
        return {"date": now.date(), "lessons": []}
    if not term.starts_on <= now.date() <= term.ends_on:
        return {"date": now.date(), "lessons": []}
    rows = teacher_lessons(staff, term).filter(day=now.weekday()).order_by("period__position")
    lessons = []
    for lesson in rows:
        starts = lesson.period.starts_at
        ends = lesson.period.ends_at
        state = "done" if now.time() >= ends else "now" if now.time() >= starts else "upcoming"
        school_class = lesson.timetable.school_class
        lessons.append(
            {
                "starts_at": starts,
                "ends_at": ends,
                "state": state,
                "subject": lesson.assignment.subject.name,
                "school_class": {"id": str(school_class.public_id), "name": school_class.name},
                "room": lesson.room or school_class.room,
            }
        )
    return {"date": now.date(), "lessons": lessons}

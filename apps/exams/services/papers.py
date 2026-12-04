"""The exam timetable (screen 06/14): the papers of an exam by date, time and level, with
invigilators, and the clash check."""

from datetime import date

from django.utils import timezone

from apps.audit.services import record_event
from apps.core.errors import ApiError
from apps.tenancy.context import atomic

from .. import rules
from ..models import Assessment, ExamPaper


def papers(assessment: Assessment):
    return (
        ExamPaper.objects.filter(assessment=assessment)
        .select_related("subject")
        .prefetch_related("levels", "invigilators")
    )


def clash_check(assessment: Assessment) -> list[str]:
    return rules.clashes(
        [
            rules.Paper(
                p.pk,
                p.subject.name,
                p.date,
                p.starts_at,
                p.ends_at,
                frozenset(level.name for level in p.levels.all()),
                frozenset(s.last_name for s in p.invigilators.all()),
            )
            for p in papers(assessment)
        ]
    )


def _check(assessment: Assessment, data: dict) -> None:
    if data["ends_at"] <= data["starts_at"]:
        raise ApiError(
            "A paper must end after it starts.",
            code="invalid",
            extra={"ends_at": ["Must be after the start time."]},
        )
    term = assessment.term
    if not term.starts_on <= data["date"] <= term.ends_on:
        raise ApiError(
            f"Choose a date in {term.name}.",
            code="invalid",
            extra={"date": [f"Choose a date in {term.name}."]},
        )
    if not data.get("levels"):
        raise ApiError(
            "Choose who sits this paper.",
            code="invalid",
            extra={"levels": ["Choose at least one level."]},
        )


# --- telling invigilators --------------------------------------------------------------------


def day_label(day: date) -> str:
    """ "Mon 8 Dec" (strftime's %-d doesn't work on Windows)."""
    return f"{day:%a} {day.day} {day:%b}"


def paper_line(paper: ExamPaper) -> str:
    """ "Mon 8 Dec, 09:00–11:00 · Mathematics (JHS 1, JHS 2) · Hall A" """
    levels = ", ".join(level.name for level in paper.levels.all())
    parts = [
        f"{day_label(paper.date)}, {paper.starts_at:%H:%M}–{paper.ends_at:%H:%M}",
        f"{paper.subject.name} ({levels})" if levels else paper.subject.name,
    ]
    if paper.venue:
        parts.append(paper.venue)
    return " · ".join(parts)


def duties(assessment: Assessment) -> dict:
    """Staff pk → (staff, [their papers]) for an exam."""
    found: dict[int, tuple] = {}
    for paper in papers(assessment).prefetch_related("invigilators__account__user"):
        for person in paper.invigilators.all():
            found.setdefault(person.pk, (person, []))[1].append(paper)
    return found


def tell_invigilators(
    school, assessment: Assessment, *, only: set[int] | None = None, changed: bool = False
) -> int:
    """Send each invigilator (who can sign in) their papers for this exam. `only`: just these
    staff (a changed paper's old and new invigilators). Returns how many were told."""
    from apps.communication.services import notify as notifier
    from apps.notifications.events import INVIGILATION

    if school is None or assessment.timetable_published_at is None:
        return 0
    everyone = duties(assessment)
    people = only if only is not None else set(everyone)
    told = 0
    from apps.people.models import Staff

    for staff in Staff.objects.select_related("account__user").filter(pk__in=people):
        account = staff.account
        if account is None or account.status != account.Status.ACTIVE:
            continue
        mine = everyone.get(staff.pk, (staff, []))[1]
        lines = [paper_line(p) for p in mine]
        if mine:
            title = (
                f"Your invigilation changed · {assessment.name}"
                if changed
                else f"You’re invigilating · {assessment.name}"
            )
            body = "\n".join(lines)
        else:
            title = f"No invigilation for you · {assessment.name}"
            body = "You’re no longer down to invigilate any paper in this exam."
        notifier.notify(
            school,
            INVIGILATION,
            accounts=[account],
            title=title,
            body=body,
            link=f"/exams/timetable?assessment={assessment.public_id}",
            action_label="View timetable",
            dedupe=f"invigilation:{assessment.public_id}:{staff.pk}:{timezone.now().isoformat()}",
            email=(
                title,
                f"Hello {staff.full_name},\n\n"
                + (
                    "These are the papers you invigilate:\n\n"
                    + "\n".join(f"• {line}" for line in lines)
                    if mine
                    else body
                )
                + "\n\nThe full timetable is in the app under Exams & Results → Exam timetable.",
            ),
        )
        told += 1
    return told


def remind_today(school, today: date | None = None) -> int:
    """The morning of an exam day: each invigilator's papers today (published exams only)."""
    from apps.communication.services import notify as notifier
    from apps.notifications.events import INVIGILATION

    today = today or timezone.localdate()
    found: dict[int, tuple] = {}
    todays = (
        ExamPaper.objects.filter(date=today, assessment__timetable_published_at__isnull=False)
        .select_related("subject", "assessment")
        .prefetch_related("levels", "invigilators__account__user")
        .order_by("starts_at")
    )
    for paper in todays:
        for person in paper.invigilators.all():
            found.setdefault(person.pk, (person, []))[1].append(paper)
    told = 0
    for staff, mine in found.values():
        account = staff.account
        if account is None or account.status != account.Status.ACTIVE:
            continue
        first = mine[0]
        notifier.notify(
            school,
            INVIGILATION,
            accounts=[account],
            title=f"Invigilating today · {first.starts_at:%H:%M} {first.subject.name}",
            body="\n".join(paper_line(p) for p in mine),
            link=f"/exams/timetable?assessment={first.assessment.public_id}",
            action_label="View timetable",
            dedupe=f"invigilating_today:{staff.pk}:{today.isoformat()}",
            email=(
                "You’re invigilating today",
                f"Hello {staff.full_name},\n\nToday you invigilate:\n\n"
                + "\n".join(f"• {paper_line(p)}" for p in mine),
            ),
        )
        told += 1
    return told


def save(
    assessment: Assessment,
    data: dict,
    *,
    paper: ExamPaper | None = None,
    by=None,
    request=None,
    school=None,
) -> ExamPaper:
    current = (
        {
            "date": paper.date,
            "starts_at": paper.starts_at,
            "ends_at": paper.ends_at,
            "levels": list(paper.levels.all()),
        }
        if paper
        else {}
    )
    _check(assessment, {**current, **data})
    before = set(paper.invigilators.values_list("pk", flat=True)) if paper else set()
    with atomic():
        if paper is None:
            paper = ExamPaper(assessment=assessment)
        for field in ("subject", "date", "starts_at", "ends_at", "venue"):
            if field in data:
                setattr(paper, field, data[field])
        paper.save()
        if "levels" in data:
            paper.levels.set(data["levels"])
        if "invigilators" in data:
            paper.invigilators.set(data["invigilators"])
    # Already published: tell the old and new invigilators of this paper.
    after = set(paper.invigilators.values_list("pk", flat=True))
    tell_invigilators(school, assessment, only=before | after, changed=True)
    return paper


def remove(paper: ExamPaper, *, by=None, school=None) -> None:
    people = set(paper.invigilators.values_list("pk", flat=True))
    with atomic():
        paper.delete(by=by)
    tell_invigilators(school, paper.assessment, only=people, changed=True)


def publish(assessment: Assessment, *, by=None, request=None, school=None) -> Assessment:
    problems = clash_check(assessment)
    if problems:
        raise ApiError(
            problems[0] + " Fix the clashes before publishing.",
            code="has_clashes",
            extra={"clashes": problems},
        )
    if not ExamPaper.objects.filter(assessment=assessment).exists():
        raise ApiError("Add the papers first.", code="no_papers")
    with atomic():
        assessment.timetable_published_at = timezone.now()
        assessment.save(update_fields=["timetable_published_at", "updated_at"])
        record_event(
            "exams.timetable_published",
            actor=by,
            target=assessment,
            summary=f"{assessment.name} · {papers(assessment).count()} papers",
            request=request,
        )
    tell_invigilators(school, assessment)
    return assessment


def grid(assessment: Assessment, *, group: str | None = None) -> dict:
    """Rows of date + time; a column per level of the group; who invigilates."""
    from apps.academics.models import GradeLevel

    levels = GradeLevel.objects.order_by("position")
    if group:
        levels = levels.filter(group=group)
    levels = list(levels)
    wanted = {level.pk for level in levels}
    rows: dict[tuple, dict] = {}
    for paper in papers(assessment):
        sitting = [level for level in paper.levels.all() if level.pk in wanted]
        if not sitting:
            continue
        key = (paper.date, paper.starts_at, paper.ends_at)
        row = rows.setdefault(
            key,
            {
                "date": paper.date,
                "starts_at": paper.starts_at,
                "ends_at": paper.ends_at,
                "papers": {},
                "invigilators": [],
                "venues": set(),
                "ids": [],
            },
        )
        for level in sitting:
            row["papers"][str(level.public_id)] = {
                "id": str(paper.public_id),
                "subject": paper.subject.name,
            }
        for person in paper.invigilators.all():
            if person.last_name not in row["invigilators"]:
                row["invigilators"].append(person.last_name)
        if paper.venue:
            row["venues"].add(paper.venue)
        row["ids"].append(str(paper.public_id))
    return {
        "levels": [{"id": str(level.public_id), "name": level.name} for level in levels],
        "rows": [{**row, "venues": sorted(row["venues"])} for _, row in sorted(rows.items())],
    }

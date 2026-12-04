"""The school calendar: events staff add, plus term dates and published exam timetables, so
"Coming up" (admin dashboard) and "School calendar" (parent dashboard) need no double entry."""

from datetime import date, timedelta

from django.db.models import Min, Q
from django.utils import timezone

from apps.audit.services import record_event
from apps.core.errors import ApiError
from apps.tenancy.context import atomic

from ..models import CalendarEvent, Term

FIELDS = ("title", "starts_on", "ends_on", "starts_at", "location", "audience", "note")
SEES = {
    "staff": {"everyone", "staff"},
    "parent": {"everyone", "parents"},
    "student": {"everyone", "students"},
}


def audiences(account) -> set[str]:
    return SEES.get(account.role.kind, {"everyone"})


def save(data: dict, *, event: CalendarEvent | None = None, by=None, request=None) -> CalendarEvent:
    starts_on = data.get("starts_on") or (event.starts_on if event else None)
    ends_on = data.get("ends_on", event.ends_on if event else None)
    if ends_on and starts_on and ends_on < starts_on:
        raise ApiError(
            "The event can’t end before it starts.",
            code="invalid",
            extra={"ends_on": ["Choose a date on or after the start."]},
        )
    with atomic():
        event = event or CalendarEvent(created_by=by)
        for field in FIELDS:
            if field in data:
                setattr(event, field, data[field])
        event.save()
        record_event(
            "academics.event_saved",
            actor=by,
            target=event,
            request=request,
            summary=f"{event.starts_on:%d %b %Y} {event.title}",
        )
    return event


def _events(seen: set[str], start: date, end: date) -> list[dict]:
    found = CalendarEvent.objects.filter(audience__in=seen, starts_on__lte=end).filter(
        Q(starts_on__gte=start) | Q(ends_on__gte=start)
    )
    return [
        {
            "kind": "event",
            "id": str(e.public_id),
            "title": e.title,
            "date": max(e.starts_on, start) if e.ends_on else e.starts_on,
            "ends_on": e.ends_on,
            "time": e.starts_at,
            "location": e.location,
            "detail": e.note,
            "audience": e.audience,
        }
        for e in found
    ]


def _terms(start: date, end: date) -> list[dict]:
    items = []
    for term in Term.objects.select_related("year").filter(
        Q(starts_on__range=(start, end))
        | Q(ends_on__range=(start, end))
        | Q(break_starts_on__range=(start, end))
    ):
        for day, title in (
            (term.starts_on, f"{term.name} begins"),
            (term.break_starts_on, f"{term.name} mid-term break"),
            (term.ends_on, f"{term.name} ends"),
        ):
            if day and start <= day <= end:
                items.append(
                    {
                        "kind": "term",
                        "id": str(term.public_id),
                        "title": title,
                        "date": day,
                        "ends_on": term.break_ends_on if "break" in title else None,
                        "time": None,
                        "location": "",
                        "detail": term.year.name,
                        "audience": "everyone",
                    }
                )
    return items


def _exams(start: date, end: date) -> list[dict]:
    from apps.exams.models import Assessment

    items = []
    for assessment in (
        Assessment.objects.filter(timetable_published_at__isnull=False)
        .annotate(first=Min("papers__date"))
        .filter(first__range=(start, end))
    ):
        items.append(
            {
                "kind": "exams",
                "id": str(assessment.public_id),
                "title": f"{assessment.name} begin"
                if assessment.name.lower().endswith(("exams", "examinations"))
                else f"{assessment.name} begins",
                "date": assessment.first,
                "ends_on": None,
                "time": None,
                "location": "",
                "detail": "All classes",
                "audience": "everyone",
            }
        )
    return items


def coming_up(
    account, *, today: date | None = None, days: int = 60, limit: int | None = None
) -> list[dict]:
    today = today or timezone.localdate()
    end = today + timedelta(days=days)
    items = _events(audiences(account), today, end) + _terms(today, end) + _exams(today, end)
    items.sort(key=lambda i: (i["date"], i["time"] is None, i["time"] or "", i["title"]))
    return items[:limit] if limit else items

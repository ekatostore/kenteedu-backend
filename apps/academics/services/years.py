"""Academic years and terms (wizard step 2, Academic setup → Years & terms)."""

from datetime import date

from django.utils import timezone

from apps.audit.services import record_event
from apps.core.errors import ApiError, Conflict
from apps.tenancy.context import atomic

from .. import rules
from ..models import AcademicYear, Term


class InvalidDates(ApiError):
    status_code = 400
    default_code = "invalid_dates"


def _check(name: str, starts_on: date, ends_on: date, terms: list[dict]) -> None:
    problems = rules.year_name_problems(name) + rules.term_problems(
        starts_on,
        ends_on,
        [
            rules.TermDates(
                t.get("name") or f"Term {i}",
                t["starts_on"],
                t["ends_on"],
                t.get("break_starts_on"),
                t.get("break_ends_on"),
            )
            for i, t in enumerate(terms, start=1)
        ],
    )
    if problems:
        raise InvalidDates(problems[0], extra={"problems": problems})


def save_year(data: dict, *, year: AcademicYear | None = None, by=None, request=None):
    """Create or replace a year with its terms. Terms are given in order; their numbers
    follow that order. Returns the year."""
    if year is not None and not year.is_editable:
        raise ApiError(
            "This year is closed. Past years stay read-only.", code="year_closed", status=403
        )
    terms = data["terms"]
    _check(data["name"], data["starts_on"], data["ends_on"], terms)
    with atomic():
        clash = AcademicYear.objects.filter(name=data["name"].strip())
        if year is not None:
            clash = clash.exclude(pk=year.pk)
        if clash.exists():
            raise Conflict(
                f"{data['name']} already exists.",
                code="year_exists",
                extra={"name": ["That academic year already exists."]},
            )
        creating = year is None
        if creating:
            year = AcademicYear(status=AcademicYear.Status.DRAFT)
        year.name = data["name"].strip()
        year.starts_on = data["starts_on"]
        year.ends_on = data["ends_on"]
        year.save()
        # Replace the terms: later phases attach attendance and results to terms, so this is
        # done by number (Term 1 stays Term 1) rather than by deleting everything.
        keep = []
        for number, values in enumerate(terms, start=1):
            term = Term.all_objects.filter(year=year, number=number).first() or Term(
                year=year, number=number
            )
            term.name = values.get("name") or f"Term {number}"
            term.starts_on = values["starts_on"]
            term.ends_on = values["ends_on"]
            term.break_starts_on = values.get("break_starts_on")
            term.break_ends_on = values.get("break_ends_on")
            term.deleted_at = None
            term.save()
            keep.append(term.pk)
        Term.objects.filter(year=year).exclude(pk__in=keep).delete()
        if (
            data.get("make_current")
            or not AcademicYear.objects.filter(status=AcademicYear.Status.CURRENT)
            .exclude(pk=year.pk)
            .exists()
        ):
            make_current(year)
        record_event(
            "academics.year_created" if creating else "academics.year_updated",
            actor=by,
            target=year,
            summary=f"{year.name} · {len(terms)} term{'s' if len(terms) != 1 else ''}",
            request=request,
        )
    return year


def make_current(year: AcademicYear) -> None:
    """The one year everything defaults to. The previous current year is closed."""
    with atomic():
        AcademicYear.objects.filter(status=AcademicYear.Status.CURRENT).exclude(pk=year.pk).update(
            status=AcademicYear.Status.CLOSED
        )
        AcademicYear.objects.filter(pk=year.pk).update(status=AcademicYear.Status.CURRENT)
        year.status = AcademicYear.Status.CURRENT


def current_year() -> AcademicYear | None:
    return AcademicYear.objects.filter(status=AcademicYear.Status.CURRENT).first()


def calendar(today: date | None = None) -> dict | None:
    """The header's "2026/27 · Term 1 · Week 12" (None before the first year is set)."""
    year = current_year()
    if year is None:
        return None
    today = today or timezone.localdate()
    terms = list(year.terms.all())
    term = next((t for t in terms if t.starts_on <= today <= t.ends_on), None)
    upcoming = next((t for t in terms if t.starts_on > today), None)
    on_break = bool(
        term and term.break_starts_on and term.break_starts_on <= today <= term.break_ends_on
    )
    shown = term or upcoming or (terms[-1] if terms else None)
    return {
        "year": {"id": str(year.public_id), "name": year.name, "short_name": year.short_name},
        "term": {
            "id": str(shown.public_id),
            "name": shown.name,
            "starts_on": shown.starts_on,
            "ends_on": shown.ends_on,
        }
        if shown
        else None,
        "in_term": term is not None,
        "on_mid_term_break": on_break,
        "week": rules.week_of_term(term.starts_on, today) if term else None,
        "label": " · ".join(
            part
            for part in (
                year.short_name,
                shown.name if shown else "",
                f"Week {rules.week_of_term(term.starts_on, today)}" if term else "",
            )
            if part
        ),
    }

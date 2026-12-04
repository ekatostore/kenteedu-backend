"""What billing reads from a school's own database: its terms, how many students are
enrolled, and how many SMS it has sent. Works inside the school's request (already on its
database) or from the platform (a job, the console)."""

from contextlib import contextmanager, nullcontext
from datetime import date, datetime, time

from django.utils import timezone

from apps.tenancy.context import current_school_database

from . import rules


@contextmanager
def _on(school):
    """Run against `school`'s database, entering it if needed."""
    from apps.tenancy.naming import connection_alias

    if current_school_database() == connection_alias(school.pk):
        with nullcontext():
            yield
        return
    from apps.tenancy.scope import school_scope

    with school_scope(school.pk):
        yield


def terms(school) -> list[rules.TermDates]:
    """Every term of the current and later academic years, oldest first."""
    from apps.academics.models import AcademicYear, Term

    with _on(school):
        rows = (
            Term.objects.select_related("year")
            .exclude(year__status__in=[AcademicYear.Status.CLOSED, AcademicYear.Status.ARCHIVED])
            .order_by("starts_on")
        )
        return [
            rules.TermDates(
                year=rules.short_year(t.year.name),
                number=t.number,
                name=t.name,
                starts_on=t.starts_on,
                ends_on=t.ends_on,
            )
            for t in rows
        ]


def active_students(school) -> int:
    from apps.people.models import Student

    with _on(school):
        return Student.objects.filter(status=Student.Status.ACTIVE).count()


def sms_used(school, *, since: date, until: date) -> int:
    """SMS messages (parts × numbers) the school sent in [since, until]."""
    from apps.messaging.models import MessageLog

    start = timezone.make_aware(datetime.combine(since, time.min))
    end = timezone.make_aware(datetime.combine(until, time.max))
    with _on(school):
        rows = MessageLog.objects.filter(
            channel=MessageLog.Channel.SMS,
            status=MessageLog.Status.SENT,
            sent_at__range=(start, end),
        ).values_list("sms_parts", "recipients")
        return sum((parts or 1) * len(recipients or []) for parts, recipients in rows.iterator())

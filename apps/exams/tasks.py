"""Exams background job: the morning reminder for invigilators."""

import logging

from celery import shared_task

from apps.tenancy.scope import school_scope

logger = logging.getLogger(__name__)


@shared_task
def remind_invigilators() -> int:
    """Celery beat, every morning: invigilators with papers today (published exams)."""
    from apps.tenancy import statuses
    from apps.tenancy.models import School

    from .services import papers

    told = 0
    schools = School.objects.filter(
        status__in=statuses.WRITABLE, database_status=statuses.DB_HEALTHY
    )
    for pk in schools.values_list("pk", flat=True):
        try:
            with school_scope(pk) as school:
                told += papers.remind_today(school)
        except Exception:  # one school's problem mustn't stop the others
            logger.exception("Invigilator reminders failed for school %s", pk)
    return told

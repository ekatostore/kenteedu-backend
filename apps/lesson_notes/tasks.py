"""Lesson notes background job: the reminder on the day notes are due."""

import logging

from celery import shared_task

from apps.tenancy.scope import school_scope

logger = logging.getLogger(__name__)


@shared_task
def remind_due_notes() -> int:
    """Celery beat runs this every morning; it only sends on each school's due day."""
    from apps.tenancy import statuses
    from apps.tenancy.models import School

    from . import services

    reminded = 0
    schools = School.objects.filter(
        status__in=statuses.WRITABLE, database_status=statuses.DB_HEALTHY
    )
    for pk in schools.values_list("pk", flat=True):
        try:
            with school_scope(pk) as school:
                reminded += services.due_reminders(school)
        except Exception:  # one school's problem mustn't stop the others
            logger.exception("Lesson note reminders failed for school %s", pk)
    return reminded

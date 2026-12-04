"""Scheduled reports: each morning, every school's reports that are due go out by email."""

import logging

from celery import shared_task

from apps.tenancy.scope import school_scope

logger = logging.getLogger(__name__)


@shared_task(soft_time_limit=1800, time_limit=1900)
def send_scheduled_reports() -> int:
    from apps.tenancy import statuses
    from apps.tenancy.models import School

    from .services import send_due

    sent = 0
    for pk in School.objects.filter(
        status__in=statuses.WRITABLE, database_status=statuses.DB_HEALTHY
    ).values_list("pk", flat=True):
        try:
            with school_scope(pk) as school:
                sent += send_due(school)
        except Exception:  # one school's problem mustn't stop the others
            logger.exception("Scheduled reports failed for school %s", pk)
    return sent

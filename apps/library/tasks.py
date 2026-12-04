"""Library background job: overdue reminders."""

import logging

from celery import shared_task

from apps.tenancy.scope import school_scope

logger = logging.getLogger(__name__)


@shared_task
def remind_overdue_books() -> int:
    """Celery beat, every morning, for schools with the Library on."""
    from apps.tenancy import statuses
    from apps.tenancy.models import School

    from . import services

    told = 0
    schools = School.objects.filter(
        status__in=statuses.WRITABLE, database_status=statuses.DB_HEALTHY
    )
    for pk, modules in schools.values_list("pk", "allowed_modules"):
        if "library" not in (modules or []):
            continue
        try:
            with school_scope(pk) as school:
                told += services.remind_overdue(school)
        except Exception:  # one school's problem mustn't stop the others
            logger.exception("Library reminders failed for school %s", pk)
    return told

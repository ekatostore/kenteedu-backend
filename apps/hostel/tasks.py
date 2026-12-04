"""Hostel background job: exeats not back on time."""

import logging

from celery import shared_task

from apps.tenancy.scope import school_scope

logger = logging.getLogger(__name__)


@shared_task
def flag_late_exeats() -> int:
    """Celery beat, every 15 minutes, for schools with the Hostel on."""
    from apps.tenancy import statuses
    from apps.tenancy.models import School

    from . import services

    told = 0
    schools = School.objects.filter(
        status__in=statuses.WRITABLE, database_status=statuses.DB_HEALTHY
    )
    for pk, modules in schools.values_list("pk", "allowed_modules"):
        if "hostel" not in (modules or []):
            continue
        try:
            with school_scope(pk) as school:
                told += services.flag_late(school)
        except Exception:  # one school's problem mustn't stop the others
            logger.exception("Late exeats failed for school %s", pk)
    return told

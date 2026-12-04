"""Documents background job: expiry reminders."""

import logging

from celery import shared_task

from apps.tenancy.scope import school_scope

logger = logging.getLogger(__name__)


@shared_task
def remind_expiring_documents() -> int:
    """Celery beat, every morning, for schools with Documents on."""
    from apps.tenancy import statuses
    from apps.tenancy.models import School

    from . import services

    told = 0
    schools = School.objects.filter(
        status__in=statuses.WRITABLE, database_status=statuses.DB_HEALTHY
    )
    for pk, modules in schools.values_list("pk", "allowed_modules"):
        if "documents" not in (modules or []):
            continue
        try:
            with school_scope(pk) as school:
                told += services.remind_expiring(school)
        except Exception:  # one school's problem mustn't stop the others
            logger.exception("Document reminders failed for school %s", pk)
    return told

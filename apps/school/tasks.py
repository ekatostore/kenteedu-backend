import logging

from celery import shared_task

from apps.tenancy.scope import school_scope

logger = logging.getLogger(__name__)


@shared_task
def empty_recycle_bins() -> int:
    from apps.tenancy import statuses
    from apps.tenancy.models import School

    from .services import recycle_bin

    removed = 0
    schools = School.objects.filter(
        status__in=statuses.WRITABLE, database_status=statuses.DB_HEALTHY
    )
    for pk in schools.values_list("pk", flat=True):
        try:
            with school_scope(pk):
                removed += recycle_bin.empty_old()
        except Exception:
            logger.exception("Emptying the recycle bin failed for school %s", pk)
    return removed

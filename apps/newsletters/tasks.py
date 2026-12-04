"""Background jobs: sending one newsletter, and (every minute, from Celery beat) starting the
scheduled ones that are due, KenteEdu's and each school's."""

import logging

from celery import shared_task

from apps.messaging.errors import SendError, retry_delay
from apps.tenancy.context import use_platform_database
from apps.tenancy.scope import school_scope

logger = logging.getLogger(__name__)
MAX_RETRIES = 6


@shared_task(bind=True, max_retries=MAX_RETRIES, acks_late=True)
def deliver_newsletter(self, school_pk: int | None, newsletter_pk: int) -> int | None:
    from . import services
    from .models import Newsletter

    with school_scope(school_pk) if school_pk else use_platform_database() as school:
        newsletter = Newsletter.objects.filter(pk=newsletter_pk).first()
        if newsletter is None:
            return None
        try:
            return services.deliver(newsletter, school)
        except SendError as error:
            if self.request.retries < MAX_RETRIES:
                raise self.retry(exc=error, countdown=retry_delay(self.request.retries)) from error
            logger.error("Newsletter %s (school %s) stopped: %s", newsletter_pk, school_pk, error)
            return None


@shared_task
def send_due_newsletters() -> int:
    from apps.core.readiness import mark_beat
    from apps.tenancy import statuses
    from apps.tenancy.models import School

    from . import services

    mark_beat()  # System health: the beat is alive
    with use_platform_database():
        started = services.send_due(None)
    schools = School.objects.filter(
        status__in=statuses.WRITABLE, database_status=statuses.DB_HEALTHY
    )
    for pk in schools.values_list("pk", flat=True):
        try:
            with school_scope(pk) as school:
                started += services.send_due(school)
        except Exception:  # one school's problem mustn't stop the others
            logger.exception("Scheduled newsletters failed for school %s", pk)
    return started

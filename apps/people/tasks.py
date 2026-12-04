"""Background jobs for people: the student import."""

import logging

from celery import shared_task
from django.contrib.auth import get_user_model

from apps.tenancy.scope import school_scope

logger = logging.getLogger(__name__)


@shared_task(acks_late=True)
def run_student_import(school_pk: int, import_pk: int, user_id: int | None) -> dict | None:
    from .models import StudentImport
    from .services import imports

    with school_scope(school_pk):
        job = StudentImport.objects.filter(pk=import_pk, status="importing").first()
        if job is None:  # already ran (a retried delivery)
            return None
        user = get_user_model().objects.filter(pk=user_id).first() if user_id else None
        try:
            return imports.run(job, by=user)
        except Exception:
            logger.exception("Student import %s for school %s failed", import_pk, school_pk)
            StudentImport.objects.filter(pk=import_pk).update(
                status=StudentImport.Status.FAILED,
                result={
                    "error": "The import stopped unexpectedly. Students imported before "
                    "the problem were kept; upload the file again for the rest."
                },
            )
            raise


@shared_task
def run_promotion(school_pk: int, run_pk: int) -> dict | None:
    """Year-end promotion (05/08): one job for the whole school."""
    from .models import PromotionRun
    from .services import promotion

    with school_scope(school_pk) as school:
        run = (
            PromotionRun.objects.select_related("from_year", "to_year", "started_by")
            .filter(pk=run_pk, status=PromotionRun.Status.RUNNING)
            .first()
        )
        if run is None:
            return None
        return promotion.run(run, school=school).counts

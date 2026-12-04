"""Fees background jobs: generating a term's invoices, and the daily late fees."""

import logging

from celery import shared_task

from apps.tenancy.scope import school_scope

logger = logging.getLogger(__name__)


@shared_task(acks_late=True)
def generate_invoices(
    school_pk: int,
    term_pk: int,
    *,
    carry: bool = True,
    send: bool = True,
    user_pk: int | None = None,
) -> dict | None:
    """Safe to run twice: students already billed for the term are skipped."""
    from django.contrib.auth import get_user_model

    from apps.academics.models import Term

    from .services import invoices

    with school_scope(school_pk) as school:
        term = Term.objects.filter(pk=term_pk).first()
        if term is None:
            return None
        by = get_user_model().objects.filter(pk=user_pk).first() if user_pk else None
        result = invoices.generate(school, term, carry=carry, send=send, by=by)
        logger.info("Invoices for school %s, %s: %s", school_pk, term.name, result)
        return result


@shared_task
def add_late_fees() -> int:
    """Celery beat runs this daily. Only schools with the fees module."""
    from apps.tenancy import statuses
    from apps.tenancy.models import School

    from .services import invoices

    added = 0
    schools = School.objects.filter(
        status__in=statuses.WRITABLE, database_status=statuses.DB_HEALTHY
    )
    for pk, modules in schools.values_list("pk", "allowed_modules"):
        if "fees" not in (modules or []):
            continue
        try:
            with school_scope(pk):
                added += invoices.add_late_fees()
        except Exception:  # one school's problem mustn't stop the others
            logger.exception("Late fees failed for school %s", pk)
    return added


@shared_task
def check_online_payments() -> int:
    """Celery beat, hourly: parents' online payments nobody came back from (the browser's
    return and Paystack's webhook usually get there first)."""
    from apps.tenancy import statuses
    from apps.tenancy.models import School

    from .models import OnlineCheckout
    from .services import online

    paid = 0
    schools = School.objects.filter(
        status__in=statuses.WRITABLE, database_status=statuses.DB_HEALTHY
    )
    for pk, modules in schools.values_list("pk", "allowed_modules"):
        if "fees" not in (modules or []):
            continue
        try:
            with school_scope(pk) as school:
                if OnlineCheckout.objects.filter(status=OnlineCheckout.Status.PENDING).exists():
                    paid += online.reconcile(school)
        except Exception:  # one school's problem mustn't stop the others
            logger.exception("Checking online payments failed for school %s", pk)
    return paid

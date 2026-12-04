"""Every few minutes (Celery beat): unanswered support requests lapse, finished windows
close (the support account is signed out and hidden again)."""

from celery import shared_task


@shared_task
def tidy_support_sessions() -> int:
    from . import services

    return services.tidy()

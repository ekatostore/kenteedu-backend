from celery import shared_task


@shared_task
def tidy_support_sessions() -> int:
    from . import services

    return services.tidy()

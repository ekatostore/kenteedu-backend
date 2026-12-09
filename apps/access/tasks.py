import logging

from celery import shared_task

from apps.messaging.errors import SendError, retry_delay
from apps.messaging.services import send_email
from apps.tenancy.scope import school_scope
from apps.tenancy.sender_ids import send_for_school

logger = logging.getLogger(__name__)
MAX_RETRIES = 6


@shared_task(bind=True, max_retries=MAX_RETRIES)
def send_school_sms(
    self,
    school_pk: int,
    to: list[str],
    message: str,
    purpose: str,
    key: str,
    redact_body: bool = True,
) -> None:
    with school_scope(school_pk) as school:
        try:
            send_for_school(
                school,
                to=to,
                message=message,
                purpose=purpose,
                idempotency_key=key,
                redact_body=redact_body,
            )
        except SendError as error:
            if error.retryable and self.request.retries < MAX_RETRIES:
                raise self.retry(exc=error, countdown=retry_delay(self.request.retries)) from error
            logger.error("SMS %s for school %s not sent: %s", purpose, school_pk, error)


@shared_task(bind=True, max_retries=MAX_RETRIES)
def send_school_email(
    self,
    school_pk: int,
    to: list[str],
    template: str,
    context: dict,
    purpose: str,
    key: str,
    redact_body: bool = False,
) -> None:
    with school_scope(school_pk):
        try:
            send_email(
                to=to,
                template=template,
                context=context,
                purpose=purpose,
                idempotency_key=key,
                redact_body=redact_body,
            )
        except SendError as error:
            if error.retryable and self.request.retries < MAX_RETRIES:
                raise self.retry(exc=error, countdown=retry_delay(self.request.retries)) from error
            logger.error("Email %s for school %s not sent: %s", purpose, school_pk, error)

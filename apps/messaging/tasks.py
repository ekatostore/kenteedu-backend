"""Generic delivery jobs: one SMS or one templated email, retried on their own.

Email contexts are rebuilt inside the job by a "context builder" (a dotted path to a
function under apps.*), because model instances can't travel through the queue.
"""

import logging

from celery import shared_task
from django.utils.module_loading import import_string

from .errors import SendError, retry_delay
from .services import send_email, send_sms

logger = logging.getLogger(__name__)
MAX_RETRIES = 6


def _retry_or_log(task, error: SendError, what: str) -> None:
    if error.retryable and task.request.retries < MAX_RETRIES:
        raise task.retry(exc=error, countdown=retry_delay(task.request.retries)) from error
    logger.error("%s not sent: %s", what, error)


@shared_task(bind=True, max_retries=MAX_RETRIES)
def send_sms_task(self, *, to: list[str], message: str, purpose: str, idempotency_key: str):
    try:
        send_sms(to=to, message=message, purpose=purpose, idempotency_key=idempotency_key)
    except SendError as error:
        _retry_or_log(self, error, f"SMS {idempotency_key}")


@shared_task(bind=True, max_retries=MAX_RETRIES)
def send_email_task(
    self,
    *,
    to: list[str],
    template: str,
    context_builder: str,
    builder_kwargs: dict,
    purpose: str,
    idempotency_key: str,
    reply_to: list[str] | None = None,
):
    if not context_builder.startswith("apps."):
        raise ValueError(f"Context builders must live under apps.*, not {context_builder!r}")
    context = import_string(context_builder)(**builder_kwargs)
    if context is None:
        return  # the thing the email is about no longer exists
    try:
        send_email(
            to=to,
            template=template,
            context=context,
            purpose=purpose,
            idempotency_key=idempotency_key,
            reply_to=reply_to,
        )
    except SendError as error:
        _retry_or_log(self, error, f"Email {idempotency_key}")

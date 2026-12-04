"""Send SMS (Arkesel) and emails (Resend), logging each one in MessageLog.

Call these from background tasks. When sending fails they raise SendError; its `retryable`
flag tells the task whether to try again. The idempotency key makes a retry safe.
"""

import logging
from dataclasses import dataclass

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.module_loading import import_string

from .demo import real_emails, real_phones
from .errors import SendError
from .gsm import sms_length, to_gsm
from .models import MessageLog
from .sms.base import BaseSmsBackend, SmsError

logger = logging.getLogger(__name__)


def get_sms_backend() -> BaseSmsBackend:
    return import_string(settings.SMS_BACKEND)()


@dataclass(frozen=True)
class Outcome:
    log: MessageLog
    already_sent: bool = False


def _claim(key: str, **defaults) -> MessageLog:
    log, _ = MessageLog.objects.get_or_create(idempotency_key=key, defaults=defaults)
    return log


def send_sms(
    *, to: list[str], message: str, purpose: str, idempotency_key: str, redact_body: bool = False
) -> Outcome:
    """redact_body: don't keep the text in the message log (a code or a one-time link)."""
    message = to_gsm(message.strip())
    length = sms_length(message)
    log = _claim(
        idempotency_key,
        channel=MessageLog.Channel.SMS,
        purpose=purpose,
        recipients=list(to),
        body="(not stored: contains a code or a one-time link)" if redact_body else message,
        sms_parts=length.parts,
    )
    if log.status == MessageLog.Status.SENT:
        return Outcome(log=log, already_sent=True)
    to = real_phones(to)
    if not to:  # a demo school's made-up numbers (apps.messaging.demo): never sent
        return _demo_only(log)

    backend = get_sms_backend()
    log.attempts += 1
    log.provider = backend.provider
    try:
        result = backend.send(
            recipients=list(to), message=message, sender=settings.ARKESEL_SENDER_ID
        )
    except SmsError as error:
        log.status = MessageLog.Status.FAILED
        log.last_error = str(error)
        log.save(update_fields=["attempts", "provider", "status", "last_error", "updated_at"])
        logger.warning("SMS %s failed (attempt %s): %s", idempotency_key, log.attempts, error)
        raise

    log.status = MessageLog.Status.SENT
    log.provider_message_ids = result.message_ids
    log.sent_at = timezone.now()
    log.last_error = ""
    log.save()
    return Outcome(log=log)


def _demo_only(log: MessageLog) -> Outcome:
    log.status, log.provider, log.sent_at = (
        MessageLog.Status.SENT,
        "demo (not sent)",
        timezone.now(),
    )
    log.save(update_fields=["status", "provider", "sent_at", "updated_at"])
    return Outcome(log=log)


def error_text(error: BaseException) -> str:
    """str(error), but never fails: some provider errors crash while describing themselves
    (an Anymail error with no HTTP response, for example), which would hide the real problem."""
    try:
        return str(error)
    except Exception:
        return f"{type(error).__name__}: {error.args!r}"


def email_backend_name() -> str:
    """'anymail.backends.resend.EmailBackend' → 'resend'; '...backends.console...' → 'console'."""
    path = settings.MAILERS["default"].get("BACKEND", "")
    parts = path.rsplit(".", 2)
    return parts[-2] if len(parts) >= 2 else path


def _as_send_error(error: Exception) -> SendError:
    """Network problems, rate limits and provider outages are worth retrying; a rejected
    address or a bad API key isn't."""
    from anymail.exceptions import AnymailError, AnymailRequestsAPIError

    message = error_text(error)
    if isinstance(error, AnymailRequestsAPIError):
        status = getattr(error, "status_code", None)
        retryable = status is None or status == 429 or status >= 500
        return SendError(message, retryable=retryable, status_code=status)
    if isinstance(error, AnymailError):
        return SendError(message, retryable=False)
    if isinstance(error, OSError):  # connection refused, timeouts, SMTP errors
        return SendError(message, retryable=True)
    return SendError(message, retryable=False)


def render_email(template: str, context: dict) -> tuple[str, str, str]:
    """Render templates/emails/<template>.subject.txt, .txt and .html."""
    context = {
        "product_name": settings.PRODUCT_NAME,
        "site_url": settings.SITE_URL,
        "support_phone": settings.SUPPORT_PHONE,
        "support_email": settings.SUPPORT_EMAIL,
        **context,
    }
    subject = render_to_string(f"emails/{template}.subject.txt", context)
    subject = " ".join(subject.split())  # one line, no stray spaces
    text = render_to_string(f"emails/{template}.txt", context).strip() + "\n"
    html = render_to_string(f"emails/{template}.html", context)
    return subject, text, html


def send_email(
    *,
    to: list[str],
    template: str,
    context: dict,
    purpose: str,
    idempotency_key: str,
    reply_to: list[str] | None = None,
    redact_body: bool = False,
    attachments: list[tuple[str, bytes, str]] | None = None,
) -> Outcome:
    """A single (transactional) email through the configured backend — Resend in production.

    redact_body: don't keep the text in the message log (it contains a one-time link).
    attachments: [(file name, content, MIME type)], e.g. a scheduled report's CSV.
    """
    subject, text, html = render_email(template, context)
    log = _claim(
        idempotency_key,
        channel=MessageLog.Channel.EMAIL,
        purpose=purpose,
        recipients=list(to),
        subject=subject[:250],
        body="(not stored: contains a one-time sign-in link)" if redact_body else text,
    )
    if log.status == MessageLog.Status.SENT:
        return Outcome(log=log, already_sent=True)
    to = real_emails(to)
    if not to:  # a demo school's @example.com addresses: never sent
        return _demo_only(log)

    message = EmailMultiAlternatives(
        subject=subject,
        body=text,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=list(to),
        reply_to=reply_to or None,
    )
    message.attach_alternative(html, "text/html")
    for name, content, mimetype in attachments or []:
        message.attach(name, content, mimetype)

    log.attempts += 1
    log.provider = email_backend_name()
    try:
        message.send()
    except Exception as error:
        send_error = _as_send_error(error)
        log.status = MessageLog.Status.FAILED
        log.last_error = str(send_error)[:2000]
        log.save(update_fields=["attempts", "provider", "status", "last_error", "updated_at"])
        logger.warning(
            "Email %s failed (attempt %s): %s", idempotency_key, log.attempts, send_error
        )
        raise send_error from error

    status = getattr(message, "anymail_status", None)
    log.provider_message_ids = [status.message_id] if status and status.message_id else []
    log.status = MessageLog.Status.SENT
    log.sent_at = timezone.now()
    log.last_error = ""
    log.save()
    return Outcome(log=log)


BATCH_SIZE = 100  # Resend's batch API takes up to 100 emails per call


def send_bulk_email(
    *,
    to: list[str],
    template: str,
    context: dict,
    purpose: str,
    idempotency_key: str,
) -> int:
    """One email to many people, each getting their own copy (no one sees the others).

    With Resend (Anymail), each chunk of 100 goes as one batch call: setting merge_data makes
    Anymail use Resend's batch API. Other backends (the console locally, locmem in tests) get
    one message per person. Each chunk is logged and sent once (idempotency_key:chunk).
    Returns how many addresses were sent to (now or before)."""
    subject, text, html = render_email(template, context)
    is_anymail = settings.MAILERS["default"].get("BACKEND", "").startswith("anymail.")
    to = real_emails(to)  # a demo school's @example.com addresses are never sent
    sent = 0
    for index in range(0, len(to), BATCH_SIZE):
        chunk = list(to[index : index + BATCH_SIZE])
        log = _claim(
            f"{idempotency_key}:{index // BATCH_SIZE}",
            channel=MessageLog.Channel.EMAIL,
            purpose=purpose,
            recipients=chunk,
            subject=subject[:250],
            body=text,
        )
        if log.status == MessageLog.Status.SENT:
            sent += len(chunk)
            continue
        log.attempts += 1
        log.provider = email_backend_name()
        try:
            if is_anymail:
                message = EmailMultiAlternatives(
                    subject=subject, body=text, from_email=settings.DEFAULT_FROM_EMAIL, to=chunk
                )
                message.attach_alternative(html, "text/html")
                message.merge_data = {address: {} for address in chunk}
                message.send()
            else:  # the console locally, locmem in tests: one message each
                for address in chunk:
                    one = EmailMultiAlternatives(
                        subject=subject,
                        body=text,
                        from_email=settings.DEFAULT_FROM_EMAIL,
                        to=[address],
                    )
                    one.attach_alternative(html, "text/html")
                    one.send()
        except Exception as error:
            send_error = _as_send_error(error)
            log.status = MessageLog.Status.FAILED
            log.last_error = str(send_error)[:2000]
            log.save(update_fields=["attempts", "provider", "status", "last_error", "updated_at"])
            raise send_error from error
        log.status = MessageLog.Status.SENT
        log.sent_at = timezone.now()
        log.last_error = ""
        log.save()
        sent += len(chunk)
    return sent

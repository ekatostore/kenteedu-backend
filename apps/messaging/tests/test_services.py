from unittest.mock import patch

import pytest
import requests
from anymail.exceptions import AnymailRequestsAPIError
from django.core import mail

from apps.messaging.errors import SendError
from apps.messaging.models import MessageLog
from apps.messaging.services import error_text, send_email, send_sms
from apps.messaging.sms.base import SmsError

pytestmark = pytest.mark.django_db


def test_send_sms_logs_and_converts_to_gsm(sms_outbox):
    outcome = send_sms(
        to=["+233248135520"],
        message="We’ve got it — fees ₵450",
        purpose="test",
        idempotency_key="k1",
    )
    assert sms_outbox[0].message == "We've got it - fees GHS 450"
    assert outcome.log.status == MessageLog.Status.SENT
    assert outcome.log.sms_parts == 1
    assert outcome.log.provider == "memory"


def test_same_key_sends_once(sms_outbox):
    send_sms(to=["+233248135520"], message="Hello", purpose="test", idempotency_key="once")
    again = send_sms(to=["+233248135520"], message="Hello", purpose="test", idempotency_key="once")
    assert again.already_sent
    assert len(sms_outbox) == 1


def test_failed_sms_is_logged_and_raised():
    with (
        patch(
            "apps.messaging.sms.memory.MemorySmsBackend.send",
            side_effect=SmsError("down", retryable=True),
        ),
        pytest.raises(SendError) as caught,
    ):
        send_sms(to=["+233248135520"], message="Hello", purpose="test", idempotency_key="fail")
    assert caught.value.retryable
    log = MessageLog.objects.get(idempotency_key="fail")
    assert log.status == MessageLog.Status.FAILED
    assert log.attempts == 1
    assert "down" in log.last_error


def test_send_email_renders_text_and_html():
    from types import SimpleNamespace

    message = SimpleNamespace(
        reference="MSG-2026-0001",
        full_name="Kofi & Sons",
        school_name="",
        message="Hello <b>there</b>",
        reply_to="kofi@example.test",
    )
    send_email(
        to=["support@example.test"],
        template="contact_team_alert",
        context={
            "message": message,
            "topic": "Pricing and billing",
            "reply_to_display": "kofi@example.test",
            "reply_by_email": True,
            "admin_url": "https://api.example.test/admin/",
        },
        purpose="test",
        idempotency_key="email-1",
    )
    [sent] = mail.outbox
    assert sent.subject == "[Pricing and billing] Kofi & Sons (MSG-2026-0001)"  # not escaped
    assert "Hello <b>there</b>" in sent.body  # plain text isn't escaped
    html, mimetype = sent.alternatives[0]
    assert mimetype == "text/html"
    assert "Hello &lt;b&gt;there&lt;/b&gt;" in html  # HTML is
    assert MessageLog.objects.get(idempotency_key="email-1").status == MessageLog.Status.SENT


def _send_with_error(error, key):
    from types import SimpleNamespace

    context = {
        "message": SimpleNamespace(
            reference="R", full_name="A", school_name="", message="Hello", reply_to="a@example.test"
        ),
        "topic": "Other",
        "reply_to_display": "a@example.test",
        "reply_by_email": True,
        "admin_url": "x",
    }
    with (
        patch("django.core.mail.EmailMultiAlternatives.send", side_effect=error),
        pytest.raises(SendError) as caught,
    ):
        send_email(
            to=["a@example.test"],
            template="contact_team_alert",
            context=context,
            purpose="test",
            idempotency_key=key,
        )
    return caught.value


def _provider_error(status: int) -> AnymailRequestsAPIError:
    response = requests.Response()
    response.status_code = status
    response.reason = "Provider said no"
    response._content = b'{"message": "rejected"}'
    response.encoding = "utf-8"
    error = AnymailRequestsAPIError("Resend API error", response=response)
    error.status_code = status
    return error


@pytest.mark.parametrize(("status", "retryable"), [(429, True), (503, True), (422, False)])
def test_email_provider_errors(status, retryable):
    error = _send_with_error(_provider_error(status), f"e-{status}")
    assert error.retryable is retryable
    log = MessageLog.objects.get(idempotency_key=f"e-{status}")
    assert log.status == MessageLog.Status.FAILED


def test_provider_error_without_a_response_is_still_logged_and_retried():
    # Anymail errors with no HTTP response (e.g. a dropped connection) fail in str().
    error = AnymailRequestsAPIError("connection dropped")
    error.status_code = 503
    send_error = _send_with_error(error, "e-no-response")
    assert send_error.retryable is True
    log = MessageLog.objects.get(idempotency_key="e-no-response")
    assert "AnymailRequestsAPIError" in log.last_error


def test_error_text_never_fails():
    class Broken(Exception):
        def __str__(self):
            raise AttributeError("boom")

    assert error_text(Broken("x")) == "Broken: ('x',)"

import pytest
from django.test import RequestFactory

from apps.audit.models import AuditEvent
from apps.audit.services import client_ip, record_event
from apps.contact.models import ContactMessage

pytestmark = pytest.mark.django_db


def _target():
    return ContactMessage.objects.create(
        reference="MSG-2026-0001",
        full_name="Kofi Mensah",
        reply_channel="email",
        reply_to="kofi@example.test",
        topic="other",
        message="Hello there, a question.",
    )


def test_records_who_what_and_where():
    request = RequestFactory().post("/", REMOTE_ADDR="196.0.0.7", HTTP_USER_AGENT="Firefox")
    event = record_event(
        "contact_message.created", target=_target(), actor_label="Website visitor", request=request
    )
    event.refresh_from_db()
    assert event.action == "contact_message.created"
    assert event.target_type == "contact.contactmessage"
    assert event.target_label.startswith("MSG-2026-0001")
    assert event.ip_address == "196.0.0.7"
    assert event.user_agent == "Firefox"


def test_events_cannot_be_changed_or_deleted():
    event = record_event("something.happened")
    event.action = "something.else"
    with pytest.raises(ValueError):
        event.save()
    with pytest.raises(ValueError):
        event.delete()
    assert AuditEvent.objects.count() == 1


def test_client_ip_behind_one_proxy(settings):
    settings.REST_FRAMEWORK = {**settings.REST_FRAMEWORK, "NUM_PROXIES": 1}
    request = RequestFactory().get(
        "/", REMOTE_ADDR="10.0.0.1", HTTP_X_FORWARDED_FOR="1.2.3.4, 41.66.1.2"
    )
    assert client_ip(request) == "41.66.1.2"


def test_client_ip_ignores_forwarded_header_without_proxies():
    request = RequestFactory().get("/", REMOTE_ADDR="10.0.0.1", HTTP_X_FORWARDED_FOR="1.2.3.4")
    assert client_ip(request) == "10.0.0.1"


def test_client_ip_drops_garbage(settings):
    settings.REST_FRAMEWORK = {**settings.REST_FRAMEWORK, "NUM_PROXIES": 1}
    request = RequestFactory().get("/", REMOTE_ADDR="10.0.0.1", HTTP_X_FORWARDED_FOR="not-an-ip")
    assert client_ip(request) is None

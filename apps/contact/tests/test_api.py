import re

import pytest
from django.core import mail

from apps.contact.models import ContactMessage

URL = "/api/v1/contact/messages/"
pytestmark = pytest.mark.django_db


def payload(**overrides):
    body = {
        "full_name": "Kofi Mensah",
        "reply_channel": "email",
        "reply_to": "Kofi.Mensah@Example.test",
        "school_name": "Tema Hills School",
        "topic": "pricing",
        "message": "How does the yearly plan work for 400 students?",
        "meta": {"honeypot": "", "elapsed_ms": 30_000},
    }
    body.update(overrides)
    return body


def send(api_client, body, capture):
    with capture(execute=True):
        return api_client.post(URL, body, format="json")


def test_saves_the_message_and_alerts_the_team(api_client, django_capture_on_commit_callbacks):
    response = send(api_client, payload(), django_capture_on_commit_callbacks)

    assert response.status_code == 201, response.json()
    reference = response.json()["reference"]
    assert re.fullmatch(r"MSG-\d{4}-0001", reference)

    message = ContactMessage.objects.get()
    assert message.reply_channel == "email"
    assert message.reply_to == "kofi.mensah@example.test"

    [alert] = mail.outbox
    assert alert.to == ["support@example.test"]
    assert alert.reply_to == ["kofi.mensah@example.test"]
    assert "[Pricing and billing] Kofi Mensah, Tema Hills School" in alert.subject
    assert reference in alert.subject


def test_phone_replies_are_normalised_and_not_used_as_reply_to(
    api_client, django_capture_on_commit_callbacks
):
    send(
        api_client,
        payload(reply_to="024 813 5520", reply_channel="phone"),
        django_capture_on_commit_callbacks,
    )

    message = ContactMessage.objects.get()
    assert message.reply_channel == "phone"
    assert message.reply_to == "+233248135520"
    [alert] = mail.outbox
    assert alert.reply_to == []
    assert "024 813 5520" in alert.body


def test_channel_is_worked_out_by_the_api(api_client, django_capture_on_commit_callbacks):
    send(api_client, payload(reply_channel="phone"), django_capture_on_commit_callbacks)
    assert ContactMessage.objects.get().reply_channel == "email"


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("full_name", "", "Enter your name."),
        ("full_name", "x" * 121, "Your name must be 120 characters or fewer."),
        ("reply_to", "", "Enter an email address or phone number so we can reply."),
        (
            "reply_to",
            "kofi@",
            "Enter an email address in the correct format, like name@example.com.",
        ),
        ("reply_to", "12345", "Enter an email address, or a Ghana phone number like 024 123 4567."),
        ("school_name", "x" * 161, "The school name must be 160 characters or fewer."),
        ("topic", "", "Choose what your message is about."),
        ("topic", "gossip", "Choose what your message is about."),
        ("message", "Hi", "Tell us a little more — at least 10 characters."),
        ("message", "x" * 2001, "Keep your message under 2,000 characters."),
    ],
)
def test_validation_messages(api_client, field, value, message):
    response = api_client.post(URL, payload(**{field: value}), format="json")
    assert response.status_code == 400
    assert response.json()[field] == [message]


def test_school_name_is_optional(api_client, django_capture_on_commit_callbacks):
    response = send(api_client, payload(school_name=None), django_capture_on_commit_callbacks)
    assert response.status_code == 201
    assert ContactMessage.objects.get().school_name == ""


def test_bots_get_a_decoy(api_client):
    response = api_client.post(URL, payload(meta={"honeypot": "spam"}), format="json")
    assert response.status_code == 201
    assert response.json()["reference"].startswith("MSG-")
    assert ContactMessage.objects.count() == 0
    assert mail.outbox == []

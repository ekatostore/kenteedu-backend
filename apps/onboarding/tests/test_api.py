import re
from datetime import timedelta

import pytest
from django.core import mail
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.messaging.models import MessageLog
from apps.onboarding.models import OnboardingRequest

URL = "/api/v1/onboarding/requests/"
pytestmark = pytest.mark.django_db


def post(api_client, payload, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        return api_client.post(URL, payload, format="json")


def test_creates_the_request_and_returns_a_reference(
    api_client, join_payload, django_capture_on_commit_callbacks
):
    response = post(api_client, join_payload(), django_capture_on_commit_callbacks)

    assert response.status_code == 201, response.json()
    body = response.json()
    assert re.fullmatch(r"REQ-\d{4}-0001", body["reference"])
    assert body["confirmation_channels"] == ["sms", "email"]

    saved = OnboardingRequest.objects.get()
    assert saved.reference == body["reference"]
    assert saved.status == OnboardingRequest.Status.NEW
    assert saved.contact_phone == "+233244123456"
    assert saved.contact_email == "ama.owusu@northbridge.edu.gh"
    assert saved.website == "https://northbridge.edu.gh"
    assert saved.optional_modules == ["fees", "transport"]
    assert saved.current_system == "paper-excel"
    assert saved.start_term == ""
    assert saved.notes == ""
    assert saved.consent_at is not None
    assert AuditEvent.objects.filter(action="onboarding_request.created").count() == 1


def test_sends_the_confirmation_sms(
    api_client, join_payload, sms_outbox, django_capture_on_commit_callbacks
):
    response = post(api_client, join_payload(), django_capture_on_commit_callbacks)

    assert len(sms_outbox) == 1
    sms = sms_outbox[0]
    assert sms.recipients == ["+233244123456"]
    assert sms.message.startswith("KenteEdu: Thank you, Ama. Request received for Northbridge")
    assert response.json()["reference"] in sms.message
    log = MessageLog.objects.get(channel="sms")
    assert log.status == MessageLog.Status.SENT
    assert log.sms_parts == 1


def test_emails_the_school_and_the_team(
    api_client, join_payload, django_capture_on_commit_callbacks
):
    response = post(api_client, join_payload(), django_capture_on_commit_callbacks)
    reference = response.json()["reference"]

    by_recipient = {tuple(message.to): message for message in mail.outbox}
    confirmation = by_recipient[("ama.owusu@northbridge.edu.gh",)]
    assert reference in confirmation.subject
    assert "Thank you, Ama Owusu!" in confirmation.body
    assert "will call you on 024 412 3456 on" in confirmation.body
    assert confirmation.reply_to == ["help@example.test"]
    assert confirmation.alternatives  # HTML version

    alert = by_recipient[("team@example.test",)]
    assert "Northbridge International School" in alert.subject
    assert alert.reply_to == ["ama.owusu@northbridge.edu.gh"]
    assert "Fees & payments, Transport" in alert.body
    assert "/admin/onboarding/onboardingrequest/" in alert.body


def test_no_team_email_when_no_one_is_listed(
    api_client, join_payload, settings, django_capture_on_commit_callbacks
):
    settings.ONBOARDING_ALERT_EMAILS = []
    post(api_client, join_payload(), django_capture_on_commit_callbacks)
    assert [message.to for message in mail.outbox] == [["ama.owusu@northbridge.edu.gh"]]


def test_repeat_within_a_day_returns_the_same_reference(
    api_client, join_payload, sms_outbox, django_capture_on_commit_callbacks
):
    first = post(api_client, join_payload(), django_capture_on_commit_callbacks)
    second = post(api_client, join_payload(), django_capture_on_commit_callbacks)

    assert second.status_code == 200
    assert second.json()["reference"] == first.json()["reference"]
    assert OnboardingRequest.objects.count() == 1
    assert len(sms_outbox) == 1


def test_a_new_request_after_a_day_is_saved(
    api_client, join_payload, django_capture_on_commit_callbacks
):
    post(api_client, join_payload(), django_capture_on_commit_callbacks)
    OnboardingRequest.objects.update(created_at=timezone.now() - timedelta(days=2))
    response = post(api_client, join_payload(), django_capture_on_commit_callbacks)
    assert response.status_code == 201
    assert OnboardingRequest.objects.count() == 2


def test_unknown_modules_are_dropped(api_client, join_payload, django_capture_on_commit_callbacks):
    payload = join_payload(needs__optional_modules=["fees", "teleportation", "fees", "library"])
    post(api_client, payload, django_capture_on_commit_callbacks)
    assert OnboardingRequest.objects.get().optional_modules == ["fees", "library"]


def test_date_is_optional(api_client, join_payload, django_capture_on_commit_callbacks):
    response = post(
        api_client, join_payload(call__preferred_date=None), django_capture_on_commit_callbacks
    )
    assert response.status_code == 201
    assert OnboardingRequest.objects.get().preferred_date is None


# --- validation ---------------------------------------------------------------------------


def errors(response):
    assert response.status_code == 400
    body = response.json()
    assert body["code"] == "validation_error"
    assert body["detail"] == "Please check the highlighted fields."
    return body


def test_empty_body_lists_every_section(api_client):
    body = errors(api_client.post(URL, {}, format="json"))
    for section in ("school", "contact", "needs", "call", "consent"):
        assert section in body
    assert body["consent"] == ["Please agree so our team can contact you."]


def test_field_errors_are_nested_like_the_request(api_client, join_payload):
    payload = join_payload(
        school__name="",
        school__region="Atlantis",
        contact__phone="12345",
        contact__email="not-an-email",
        needs__plan="",
    )
    body = errors(api_client.post(URL, payload, format="json"))
    assert body["school"]["name"] == ["Enter your school’s name."]
    assert body["school"]["region"] == ["Choose your region."]
    assert body["contact"]["phone"] == ["Enter a Ghana phone number, like 024 813 5520."]
    assert body["contact"]["email"] == ["Enter an email address like name@school.edu.gh."]
    assert body["needs"]["plan"] == ["Choose a plan, or “Not sure yet”."]


def test_text_length_messages(api_client, join_payload):
    body = errors(
        api_client.post(URL, join_payload(school__name="A", school__city="x" * 81), format="json")
    )
    assert body["school"]["name"] == ["That looks too short."]
    assert body["school"]["city"] == ["Use 80 characters or fewer."]


def test_bad_web_address(api_client, join_payload):
    body = errors(api_client.post(URL, join_payload(school__website="not a site"), format="json"))
    assert body["school"]["website"] == ["Enter a web address, like accragrace.edu.gh"]


@pytest.mark.parametrize(
    ("days", "message"),
    [
        (-1, "Choose today or a later date."),
        (120, "Choose a date in the next 3 months."),
    ],
)
def test_call_date_range(api_client, join_payload, days, message):
    day = timezone.localdate() + timedelta(days=days)
    while day.weekday() >= 5:  # keep the weekend rule out of this test
        day += timedelta(days=1 if days > 0 else -1)
    body = errors(
        api_client.post(URL, join_payload(call__preferred_date=day.isoformat()), format="json")
    )
    assert body["call"]["preferred_date"] == [message]


def test_no_calls_at_weekends(api_client, join_payload):
    day = timezone.localdate() + timedelta(days=1)
    while day.weekday() != 5:
        day += timedelta(days=1)
    body = errors(
        api_client.post(URL, join_payload(call__preferred_date=day.isoformat()), format="json")
    )
    assert body["call"]["preferred_date"] == [
        "We call on working days — choose a date from Monday to Friday."
    ]


def test_visits_only_in_greater_accra(api_client, join_payload):
    payload = join_payload(school__region="Ashanti", call__method="visit")
    body = errors(api_client.post(URL, payload, format="json"))
    assert body["call"]["method"][0].startswith("School visits are only available in Greater Accra")


def test_consent_is_required(api_client, join_payload):
    body = errors(api_client.post(URL, join_payload(consent=False), format="json"))
    assert body["consent"] == ["Please agree so our team can contact you."]


# --- bots and rate limits -------------------------------------------------------------------


@pytest.mark.parametrize("meta", [{"honeypot": "Acme"}, {"honeypot": "", "elapsed_ms": 800}])
def test_bots_get_a_decoy_and_nothing_is_saved(api_client, join_payload, sms_outbox, meta):
    response = api_client.post(URL, join_payload(meta=meta), format="json")
    assert response.status_code == 201
    assert re.fullmatch(r"REQ-\d{4}-\d{4}", response.json()["reference"])
    assert OnboardingRequest.objects.count() == 0
    assert sms_outbox == []
    assert mail.outbox == []


def test_rate_limit(api_client, join_payload):
    statuses = [api_client.post(URL, join_payload(), format="json").status_code for _ in range(6)]
    assert statuses[-1] == 429
    response = api_client.post(URL, join_payload(), format="json")
    assert response.json()["code"] == "throttled"

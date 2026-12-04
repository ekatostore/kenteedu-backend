import pytest

from apps.contact.models import ContactMessage
from apps.core.models import ReferenceCounter, format_reference, next_reference

pytestmark = pytest.mark.django_db


def _message(**overrides) -> ContactMessage:
    values = {
        "reference": next_reference("TST"),
        "full_name": "Kofi Mensah",
        "reply_channel": "email",
        "reply_to": "kofi@example.test",
        "topic": "pricing",
        "message": "How much for 400 students?",
    }
    values.update(overrides)
    return ContactMessage.objects.create(**values)


def test_references_count_up_per_prefix_and_year():
    first = next_reference("REQ")
    second = next_reference("REQ")
    other = next_reference("MSG")
    year = first.split("-")[1]
    assert first == f"REQ-{year}-0001"
    assert second == f"REQ-{year}-0002"
    assert other == f"MSG-{year}-0001"
    assert ReferenceCounter.objects.get(prefix="REQ").last_value == 2


def test_reference_format_grows_past_four_digits():
    assert format_reference("REQ", 2026, 148) == "REQ-2026-0148"
    assert format_reference("REQ", 2026, 12345) == "REQ-2026-12345"


def test_delete_hides_instead_of_removing():
    message = _message()
    message.delete()

    assert not ContactMessage.objects.filter(pk=message.pk).exists()
    hidden = ContactMessage.all_objects.get(pk=message.pk)
    assert hidden.is_deleted

    hidden.restore()
    assert ContactMessage.objects.filter(pk=message.pk).exists()


def test_bulk_delete_is_soft_and_hard_delete_is_real():
    _message()
    _message()
    ContactMessage.objects.all().delete()
    assert ContactMessage.objects.count() == 0
    assert ContactMessage.all_objects.count() == 2

    ContactMessage.all_objects.all().hard_delete()
    assert ContactMessage.all_objects.count() == 0


def test_public_ids_are_unique():
    assert _message().public_id != _message().public_id

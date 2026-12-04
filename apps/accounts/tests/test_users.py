import pytest

from apps.accounts.models import User

pytestmark = pytest.mark.django_db


def test_create_user_with_email_only():
    user = User.objects.create_user("Ama@Example.test", "a-long-password", full_name="Ama Owusu")
    assert user.email == "ama@example.test"
    assert user.check_password("a-long-password")
    assert not user.is_staff
    assert user.get_short_name() == "Ama"


def test_create_superuser():
    admin = User.objects.create_superuser(
        "admin@example.test", "a-long-password", full_name="Admin"
    )
    assert admin.is_staff and admin.is_superuser


def test_clean_normalises_phone():
    user = User(email="KOFI@example.test", full_name="Kofi", phone="024 813 5520")
    user.clean()
    assert user.email == "kofi@example.test"
    assert user.phone == "+233248135520"


def test_blank_phone_becomes_null_so_uniqueness_allows_many():
    user = User(email="a@example.test", full_name="A", phone="")
    user.clean()
    assert user.phone is None


def test_users_are_deactivated_not_deleted():
    user = User.objects.create_user("gone@example.test", "a-long-password-123", full_name="Gone")
    with pytest.raises(ValueError):
        user.delete()

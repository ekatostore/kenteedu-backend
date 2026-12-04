"""The full password rules: apps.access.passwords plus the checks that need the database
(not used before) and Django's validators (too common, too like your name or email)."""

from django.contrib.auth import password_validation
from django.contrib.auth.hashers import check_password
from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.core.errors import ApiError

from .. import passwords as rules
from ..models import PasswordHistory


class WeakPassword(ApiError):
    status_code = 400
    default_code = "weak_password"


def was_used_before(user, password: str) -> bool:
    if user is None or user.pk is None:
        return False
    if user.has_usable_password() and user.check_password(password):
        return True
    recent = PasswordHistory.objects.filter(user=user).values_list("password_hash", flat=True)
    return any(check_password(password, hashed) for hashed in recent[: rules.HISTORY_SIZE])


def evaluate(password: str, user=None) -> dict:
    """For the live checklist (screen 11): every rule and whether it's met."""
    met = rules.check(password)
    met["not_reused"] = bool(password) and not was_used_before(user, password)
    return {
        "rules": [
            {"key": key, "label": label, "met": met[key]} for key, label in rules.RULES.items()
        ],
        "strength": rules.strength(password),
        "ok": all(met.values()),
    }


def validate(password: str, *, confirm: str | None = None, user=None) -> None:
    """Raise WeakPassword with field errors (new_password / confirm_password)."""
    messages = rules.problems(password)
    if not messages:
        try:
            password_validation.validate_password(password, user=user)
        except ValidationError as error:
            messages = list(error.messages)
    if not messages and was_used_before(user, password):
        messages = ["You’ve used this password before. Choose a new one."]
    errors = {}
    if messages:
        errors["new_password"] = messages
    if confirm is not None and confirm != password:
        errors["confirm_password"] = ["The passwords don’t match."]
    if errors:
        raise WeakPassword(next(iter(errors.values()))[0], extra=errors)


def set_password(user, password: str) -> None:
    """Save a new password and remember the old one (for "not used before")."""
    if user.has_usable_password():
        PasswordHistory.objects.create(user=user, password_hash=user.password)
    user.set_password(password)
    user.save(update_fields=["password"])
    stale = PasswordHistory.objects.filter(user=user).values_list("pk", flat=True)[
        rules.HISTORY_SIZE :
    ]
    PasswordHistory.objects.filter(pk__in=list(stale)).delete()
    from ..models import SchoolAccount

    SchoolAccount.objects.filter(user=user).update(password_changed_at=timezone.now())

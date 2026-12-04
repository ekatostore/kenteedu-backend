"""Model fields."""

from functools import lru_cache

from django.conf import settings
from django.core.signals import setting_changed
from django.db import models

from .crypto import FieldCipher


@lru_cache(maxsize=1)
def field_cipher() -> FieldCipher:
    return FieldCipher(settings.FIELD_ENCRYPTION_KEY, settings.FIELD_ENCRYPTION_OLD_KEYS)


def _reset_cipher(*, setting, **kwargs):
    if setting in {"FIELD_ENCRYPTION_KEY", "FIELD_ENCRYPTION_OLD_KEYS"}:
        field_cipher.cache_clear()


setting_changed.connect(_reset_cipher)


class EncryptedTextField(models.TextField):
    """Text that is encrypted before it reaches the database. "" stays "" (not encrypted).

    Can't be searched or indexed: use it for secrets only.
    """

    description = "Encrypted text"

    def from_db_value(self, value, expression, connection):
        if value in (None, ""):
            return value
        return field_cipher().decrypt(value)

    def get_prep_value(self, value):
        value = super().get_prep_value(value)
        if value in (None, ""):
            return value
        return field_cipher().encrypt(value)

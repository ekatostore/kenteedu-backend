import base64
import hashlib
from collections.abc import Iterable

from cryptography.fernet import Fernet, InvalidToken, MultiFernet


class DecryptionError(Exception):
    pass


def _fernet(secret: str) -> Fernet:
    if not secret:
        raise ValueError("An encryption key can't be empty.")
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest()))


class FieldCipher:
    def __init__(self, current_key: str, old_keys: Iterable[str] = ()):
        self._cipher = MultiFernet([_fernet(current_key), *(_fernet(key) for key in old_keys)])

    def encrypt(self, plaintext: str) -> str:
        return self._cipher.encrypt(plaintext.encode()).decode()

    def decrypt(self, token: str) -> str:
        try:
            return self._cipher.decrypt(token.encode()).decode()
        except InvalidToken as error:
            raise DecryptionError("Couldn't decrypt the value with the configured keys.") from error

    def rotate(self, token: str) -> str:
        try:
            return self._cipher.rotate(token.encode()).decode()
        except InvalidToken as error:
            raise DecryptionError("Couldn't decrypt the value with the configured keys.") from error

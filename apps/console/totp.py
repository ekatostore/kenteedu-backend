"""Time-based one-time passwords (RFC 6238) for authenticator apps. Pure Python.

SHA-1, 30-second steps and 6 digits: the settings every authenticator app supports
(Google Authenticator, Microsoft Authenticator, 1Password, Authy...).
"""

import base64
import hashlib
import hmac
import re
import secrets
import struct
import time
from urllib.parse import quote, urlencode

STEP_SECONDS = 30
DIGITS = 6
SECRET_BYTES = 20  # 160 bits, as RFC 4226 recommends


def new_secret() -> str:
    """A base32 secret without padding, e.g. 'JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP'."""
    return base64.b32encode(secrets.token_bytes(SECRET_BYTES)).decode().rstrip("=")


def _key(secret: str) -> bytes:
    cleaned = secret.replace(" ", "").upper()
    return base64.b32decode(cleaned + "=" * (-len(cleaned) % 8))


def code_at_step(secret: str, step: int, *, digits: int = DIGITS) -> str:
    digest = hmac.new(_key(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(number % 10**digits).zfill(digits)


def step_at(timestamp: float) -> int:
    return int(timestamp // STEP_SECONDS)


def normalise_code(code: str) -> str | None:
    """'123 456' / '123-456' → '123456'. None if it isn't 6 digits."""
    cleaned = re.sub(r"[\s-]", "", code or "")
    return cleaned if re.fullmatch(rf"\d{{{DIGITS}}}", cleaned) else None


def verify(
    secret: str,
    code: str,
    *,
    now: float | None = None,
    window: int = 1,
    last_used_step: int | None = None,
) -> int | None:
    """The time step the code belongs to, or None if it's wrong, expired or already used.

    Accepts the current step and `window` steps either side (clock drift). Steps at or
    before `last_used_step` are rejected, so a code can't be replayed.
    """
    candidate = normalise_code(code)
    if candidate is None or not secret:
        return None
    current = step_at(time.time() if now is None else now)
    for step in range(current - window, current + window + 1):
        if last_used_step is not None and step <= last_used_step:
            continue
        if hmac.compare_digest(code_at_step(secret, step), candidate):
            return step
    return None


def provisioning_uri(secret: str, *, account: str, issuer: str) -> str:
    """otpauth:// link for a QR code (the frontend draws the QR)."""
    label = quote(f"{issuer}:{account}")
    query = urlencode(
        {
            "secret": secret,
            "issuer": issuer,
            "algorithm": "SHA1",
            "digits": DIGITS,
            "period": STEP_SECONDS,
        }
    )
    return f"otpauth://totp/{label}?{query}"

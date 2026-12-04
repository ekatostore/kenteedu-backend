"""Helpers for tests (not used by the app itself)."""

import time

from . import totp
from .authentication import SESSION_VERSION_KEY


def current_code(secret: str) -> str:
    return totp.code_at_step(secret, totp.step_at(time.time()))


def console_login(client, account) -> None:
    """Sign a test client in as this staff member without spending a TOTP code."""
    client.force_login(account.user)
    session = client.session
    session[SESSION_VERSION_KEY] = account.credentials_version
    session.save()

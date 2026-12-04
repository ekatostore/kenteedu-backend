"""Tickets for the live connection.

The school app talks to the API through its own /api forwarding (first-party cookies), but
that forwarding can't carry a WebSocket, so the browser connects to the API's own address
instead. It can't send the school's session cookie there, so it first asks /api for a
ticket: signed, for one school and one person, good for 60 seconds and one connection.
"""

import secrets
from dataclasses import dataclass

from django.conf import settings
from django.core import signing
from django.core.cache import cache

SALT = "live.ticket"
MAX_AGE = 60  # seconds


@dataclass(frozen=True)
class Holder:
    school: int  # the platform School's pk
    account: int  # the SchoolAccount's pk in that school's database


def issue(school, account) -> str:
    return signing.dumps(
        {
            "s": school.pk,
            "a": account.pk,
            "v": account.credentials_version,
            "n": secrets.token_urlsafe(12),
        },
        salt=SALT,
        compress=True,
    )


def url(ticket: str) -> str | None:
    base = settings.LIVE_URL
    if not settings.LIVE_ENABLED or not base:
        return None
    return f"{base}?ticket={ticket}"


def redeem(ticket: str) -> Holder | None:
    """The ticket's school and person if it's good (once), the school is open and the person
    still signed up; None otherwise. Runs in a worker thread (database_sync_to_async)."""
    from apps.access.models import SchoolAccount
    from apps.tenancy import statuses
    from apps.tenancy.models import School
    from apps.tenancy.scope import school_scope

    try:
        data = signing.loads(ticket, salt=SALT, max_age=MAX_AGE)
    except signing.BadSignature:
        return None
    if not cache.add(f"live:ticket:{data.get('n')}", 1, MAX_AGE * 2):
        return None  # already used
    school = School.objects.filter(pk=data.get("s"), status__in=statuses.SERVABLE).first()
    if school is None or school.database_status != statuses.DB_HEALTHY:
        return None
    with school_scope(school.pk):
        ok = SchoolAccount.objects.filter(
            pk=data.get("a"),
            status=SchoolAccount.Status.ACTIVE,
            credentials_version=data.get("v"),
        ).exists()
    return Holder(school.pk, data["a"]) if ok else None

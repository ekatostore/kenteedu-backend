"""Unsubscribe links and the list of addresses that don't get newsletters.

Each copy carries a signed token naming the database ("s" school pk, or 0 for KenteEdu)
and the recipient row, so the link works without signing in and can't be guessed. The link
is on the API's own address, so it works whatever state the school's app is in, and it
answers the one-click POST that Gmail and Yahoo send (RFC 8058).
"""

from django.core import signing
from django.utils import timezone

from .identity import api_url
from .models import NewsletterRecipient, Unsubscribe

SALT = "newsletters.unsubscribe"


def token(school_pk: int | None, recipient_pk: int) -> str:
    return signing.Signer(salt=SALT).sign_object({"s": school_pk or 0, "r": recipient_pk})


def test_token(school_pk: int | None, email: str) -> str:
    return signing.Signer(salt=SALT).sign_object({"s": school_pk or 0, "t": email})


def url(value: str) -> str:
    return api_url(f"unsubscribe/{value}/")


def read(value: str) -> dict | None:
    try:
        found = signing.Signer(salt=SALT).unsign_object(value)
    except (signing.BadSignature, ValueError, TypeError):
        return None
    return found if isinstance(found, dict) and "s" in found else None


def suppressed() -> set[str]:
    return set(Unsubscribe.objects.values_list("email", flat=True))


def is_unsubscribed(email: str) -> bool:
    return Unsubscribe.objects.filter(email=email.lower()).exists()


def leave(recipient: NewsletterRecipient, *, reason: str = Unsubscribe.Reason.UNSUBSCRIBED):
    email = recipient.email.lower()
    found, created = Unsubscribe.objects.get_or_create(
        email=email,
        defaults={"name": recipient.name, "reason": reason, "newsletter": recipient.newsletter},
    )
    if not created and reason == Unsubscribe.Reason.COMPLAINED and found.reason != reason:
        found.reason = reason
        found.save(update_fields=["reason", "updated_at"])
    if reason != Unsubscribe.Reason.BOUNCED and recipient.unsubscribed_at is None:
        recipient.unsubscribed_at = timezone.now()
        recipient.save(update_fields=["unsubscribed_at", "updated_at"])
    return found


def come_back(email: str) -> bool:
    deleted, _ = Unsubscribe.objects.filter(email=email.lower()).delete()
    return bool(deleted)

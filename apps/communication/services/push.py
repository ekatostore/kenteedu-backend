"""Phone notifications (Web Push, P1) for the school app.

A browser that turns push on sends its subscription (an endpoint at its push service plus
two keys); notify() then sends each notification there as well, when the person's settings
say "Push" for that event. Sending is a background job (communication.tasks.send_push).

- The VAPID key pair: WEB_PUSH_PRIVATE_KEY (base64url DER, from `generate_push_keys`); the
  public key the browser needs is worked out from it.
- Endpoints are only accepted at the known push services (Google, Mozilla, Apple,
  Microsoft), over https, so the API never posts to an address a browser made up.
- A subscription belongs to the device's sign-in, so it goes when that device signs out.
- Gone subscriptions (404/410 from the push service) are deleted; others after 5 failures
  in a row.
"""

import base64
import json
import logging
from functools import lru_cache
from urllib.parse import urlsplit

from django.conf import settings
from django.utils import timezone

from apps.core.errors import ApiError

logger = logging.getLogger(__name__)

PUSH_SERVICE_HOSTS = (
    "fcm.googleapis.com",  # Chrome, Edge on Android, Samsung Internet, Opera, Brave
    "android.googleapis.com",
    "push.services.mozilla.com",  # Firefox (updates.push.services.mozilla.com)
    "push.apple.com",  # Safari on iPhone, iPad and Mac (web.push.apple.com)
    "notify.windows.com",  # Edge on Windows (*.notify.windows.com)
)
MAX_FAILURES = 5
MAX_PER_ACCOUNT = 10  # devices; the oldest goes when an 11th turns push on
PAYLOAD_LIMIT = 3000  # bytes of JSON; push services take about 4 KB after encryption


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64url(text: str) -> bytes:
    text = text.strip()
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


@lru_cache(maxsize=4)
def _keys(private_key: str):
    """(cryptography private key, public key for the browser) or (None, "")."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    if not private_key:
        return None, ""
    try:
        key = serialization.load_der_private_key(_unb64url(private_key), password=None)
    except (ValueError, TypeError):
        logger.error("WEB_PUSH_PRIVATE_KEY isn't a valid key; phone notifications are off.")
        return None, ""
    if not isinstance(key, ec.EllipticCurvePrivateKey) or key.curve.name != "secp256r1":
        logger.error("WEB_PUSH_PRIVATE_KEY must be a P-256 key; phone notifications are off.")
        return None, ""
    public = key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    return key, _b64url(public)


def generate_private_key() -> str:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    der = key.private_bytes(
        serialization.Encoding.DER,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return _b64url(der)


def public_key() -> str:
    return _keys(settings.WEB_PUSH_PRIVATE_KEY)[1]


def available() -> bool:
    return bool(public_key()) and bool(settings.WEB_PUSH_CONTACT)


def allowed_endpoint(endpoint: str) -> bool:
    try:
        parts = urlsplit(endpoint)
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host or parts.port not in (None, 443):
        return False
    return any(host == known or host.endswith("." + known) for known in PUSH_SERVICE_HOSTS)


# --- subscriptions --------------------------------------------------------------------------------


def subscribe(account, device_id: int | None, *, endpoint: str, p256dh: str, auth: str):
    from apps.access.models import DeviceSession

    from ..models import PushSubscription

    if not available():
        raise ApiError(
            "Phone notifications aren't set up for this school yet.", code="push_off", status=409
        )
    if not allowed_endpoint(endpoint):
        raise ApiError(
            "This browser's push service isn't one we can send to.", code="push_endpoint"
        )
    try:
        if len(_unb64url(p256dh)) != 65 or len(_unb64url(auth)) < 16:
            raise ValueError
    except ValueError:
        raise ApiError("This browser sent keys we can't use.", code="push_keys") from None
    device = DeviceSession.objects.filter(pk=device_id, user=account.user).first()
    if device is None:
        raise ApiError(
            "Sign in again on this device, then try again.", code="push_device", status=409
        )
    # One endpoint is one browser: if someone else used this phone before, it's theirs no more.
    subscription, _ = PushSubscription.objects.update_or_create(
        endpoint=endpoint,
        defaults={
            "account": account,
            "device": device,
            "p256dh": p256dh,
            "auth": auth,
            "label": device.label[:80],
            "failures": 0,
        },
    )
    extra = list(
        PushSubscription.objects.filter(account=account)
        .order_by("-updated_at")
        .values_list("pk", flat=True)[MAX_PER_ACCOUNT:]
    )
    if extra:
        PushSubscription.objects.filter(pk__in=extra).delete()
    return subscription


def unsubscribe(account, endpoint: str) -> int:
    from ..models import PushSubscription

    deleted, _ = PushSubscription.objects.filter(account=account, endpoint=endpoint).delete()
    return deleted


def status(account, endpoint: str = "") -> dict:
    from ..models import PushSubscription

    mine = PushSubscription.objects.filter(account=account, device__expires_at__gt=timezone.now())
    return {
        "available": available(),
        "public_key": public_key() if available() else "",
        "devices": mine.count(),
        "this_device": bool(endpoint) and mine.filter(endpoint=endpoint).exists(),
    }


def in_app_link(link: str) -> bool:
    """A path inside the school app ("/fees"), never another address ("//evil.example",
    "/\\evil.example", "https://…"): the phone opens whatever a notification names."""
    return link.startswith("/") and not link.startswith(("//", "/\\")) and "\n" not in link


# --- sending ------------------------------------------------------------------------------------


def payload(
    school, *, title: str, body: str = "", link: str = "", tag: str = "", kind: str = ""
) -> dict:
    data = {
        "title": title[:120],
        "body": body[:300],
        "link": link if in_app_link(link) else "",
        "tag": tag[:64],
        "school": school.name[:60],
        "kind": kind or "notification",
    }
    while len(json.dumps(data).encode()) > PAYLOAD_LIMIT and data["body"]:
        data["body"] = data["body"][: len(data["body"]) // 2]
    return data


class Gone(Exception):
    """The push service says this subscription no longer exists (404 or 410)."""


def _webpush(subscription, data: dict, *, urgency: str) -> None:
    """One push. Raises Gone, or another exception for a failure worth counting."""
    from py_vapid import Vapid
    from pywebpush import WebPushException, webpush

    key, _ = _keys(settings.WEB_PUSH_PRIVATE_KEY)
    try:
        webpush(
            subscription_info={
                "endpoint": subscription.endpoint,
                "keys": {"p256dh": subscription.p256dh, "auth": subscription.auth},
            },
            data=json.dumps(data),
            vapid_private_key=Vapid(private_key=key),
            vapid_claims={"sub": settings.WEB_PUSH_CONTACT},
            ttl=settings.WEB_PUSH_TTL_SECONDS,
            headers={"Urgency": urgency},
            timeout=settings.WEB_PUSH_TIMEOUT_SECONDS,
        )
    except WebPushException as error:
        code = getattr(getattr(error, "response", None), "status_code", None)
        if code in (404, 410):
            raise Gone from error
        raise


def deliver(account_id: int, data: dict, *, urgency: str = "normal") -> int:
    """Send to every device this account has push on. Returns how many took it."""
    from ..models import PushSubscription

    if not available():
        return 0
    sent = 0
    subscriptions = PushSubscription.objects.filter(
        account_id=account_id, device__expires_at__gt=timezone.now()
    )
    for subscription in subscriptions:
        try:
            _webpush(subscription, data, urgency=urgency)
        except Gone:
            subscription.delete()
            continue
        except Exception as error:  # one phone's problem mustn't stop the others
            subscription.failures += 1
            if subscription.failures >= MAX_FAILURES:
                subscription.delete()
            else:
                subscription.save(update_fields=["failures", "updated_at"])
            logger.warning("Push to subscription %s failed: %s", subscription.pk, error)
            continue
        subscription.failures = 0
        subscription.last_sent_at = timezone.now()
        subscription.save(update_fields=["failures", "last_sent_at", "updated_at"])
        sent += 1
    return sent

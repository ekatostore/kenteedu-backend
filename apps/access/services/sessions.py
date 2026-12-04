"""Signed-in sessions in a school: starting one, "Signed-in devices", trusted devices and
signing out (one device, every other device, or everyone)."""

from datetime import timedelta

from django.conf import settings
from django.contrib.auth import login, logout
from django.contrib.sessions.models import Session
from django.db.models import F
from django.utils import timezone

from apps.audit.services import record_event
from apps.core.tokens import hash_token, new_token, token_matches

from .. import devices
from ..models import DeviceSession, SchoolAccount, TrustedDevice
from .common import http

VERSION_KEY = "school_credentials_version"
DEVICE_KEY = "school_device_session"
TRUSTED_COOKIE = "school_trusted_device"
REMEMBER_DAYS = 30


def _ip(request) -> str | None:
    from apps.audit.services import client_ip

    return client_ip(http(request))


def start(request, account: SchoolAccount, *, method: str, remember: bool) -> DeviceSession:
    """Sign the person in on this browser."""
    request_ = http(request)
    old_key = request_.session.session_key
    login(request_, account.user, backend="django.contrib.auth.backends.ModelBackend")
    # login() keeps the session key when this browser is still signed in as the same person
    # (signing in again from another tab, or a session brought back by a restored backup),
    # and that key already has its device row. Always start a new key, and drop the old row.
    request_.session.cycle_key()
    if old_key:
        DeviceSession.objects.filter(session_key=old_key).delete()
    # "Keep me signed in": 30 days. Otherwise until the browser closes (and at most
    # SESSION_COOKIE_AGE on the server).
    request_.session.set_expiry(REMEMBER_DAYS * 86400 if remember else 0)
    request_.session[VERSION_KEY] = account.credentials_version
    request_.session.save()
    now = timezone.now()
    device = DeviceSession.objects.create(
        user=account.user,
        session_key=request_.session.session_key,
        label=devices.describe(
            request_.META.get("HTTP_USER_AGENT"), app_name=f"{_school_short_name(request)} app"
        ),
        ip_address=_ip(request),
        method=method,
        last_seen_at=now,
        expires_at=now
        + (
            timedelta(days=REMEMBER_DAYS)
            if remember
            else timedelta(seconds=settings.SESSION_COOKIE_AGE)
        ),
    )
    request_.session[DEVICE_KEY] = device.pk
    SchoolAccount.objects.filter(pk=account.pk).update(
        last_active_at=now, failed_sign_ins=0, locked_until=None
    )
    record_event(
        "access.signed_in",
        actor=account.user,
        target=account,
        summary={"password": "With password", "sms_code": "With an SMS code"}.get(method, method),
        request=request_,
    )
    return device


def _school_short_name(request) -> str:
    school = getattr(http(request), "school", None)
    return school.name.split(" ")[0] if school else "School"


def current_device_id(request) -> int | None:
    return http(request).session.get(DEVICE_KEY)


def sign_out(request) -> None:
    request_ = http(request)
    user = request_.user if request_.user.is_authenticated else None
    key = request_.session.session_key
    support_session = request_.session.get("kenteedu_support_session")
    if user is not None:
        record_event("access.signed_out", actor=user, request=request_)
    logout(request_)
    if support_session:
        from apps.support import services as support

        support.left(support_session)
    if key:
        DeviceSession.objects.filter(session_key=key).delete()


def active_devices(user) -> list[DeviceSession]:
    """Devices whose session still exists and hasn't expired."""
    now = timezone.now()
    devices_ = list(DeviceSession.objects.filter(user=user, expires_at__gt=now))
    alive = set(
        Session.objects.filter(
            session_key__in=[d.session_key for d in devices_], expire_date__gt=now
        ).values_list("session_key", flat=True)
    )
    gone = [d.pk for d in devices_ if d.session_key not in alive]
    if gone:
        DeviceSession.objects.filter(pk__in=gone).delete()
    return [d for d in devices_ if d.session_key in alive]


def end_device(device: DeviceSession) -> None:
    Session.objects.filter(session_key=device.session_key).delete()
    device.delete()


def end_other_devices(user, *, keep_session_key: str | None) -> int:
    devices_ = DeviceSession.objects.filter(user=user)
    if keep_session_key:
        devices_ = devices_.exclude(session_key=keep_session_key)
    keys = list(devices_.values_list("session_key", flat=True))
    Session.objects.filter(session_key__in=keys).delete()
    devices_.delete()
    return len(keys)


def end_all_sessions(account: SchoolAccount, *, keep_request=None) -> None:
    """Every session (and trusted device) for this person stops working, except the
    current one when keep_request is given (e.g. after changing your own password)."""
    SchoolAccount.objects.filter(pk=account.pk).update(
        credentials_version=F("credentials_version") + 1
    )
    account.refresh_from_db(fields=["credentials_version"])
    keep = None
    if keep_request is not None:
        request_ = http(keep_request)
        request_.session[VERSION_KEY] = account.credentials_version
        keep = request_.session.session_key
    end_other_devices(account.user, keep_session_key=keep)
    TrustedDevice.objects.filter(user=account.user).delete()


def touch(request, account: SchoolAccount) -> None:
    """Keep "Last active" and the device's "last seen" roughly up to date (every 5 min)."""
    now = timezone.now()
    if account.last_active_at and now - account.last_active_at < timedelta(minutes=5):
        return
    SchoolAccount.objects.filter(pk=account.pk).update(last_active_at=now)
    account.last_active_at = now
    device_id = current_device_id(request)
    if device_id:
        DeviceSession.objects.filter(pk=device_id).update(last_seen_at=now, ip_address=_ip(request))


# --- trusted devices ("Trust this device for 30 days") ----------------------------------------


def trust_this_device(request, account: SchoolAccount) -> str:
    """Returns the token to put in the TRUSTED_COOKIE cookie."""
    token = new_token()
    TrustedDevice.objects.create(
        user=account.user,
        token_hash=hash_token(token),
        label=devices.describe(http(request).META.get("HTTP_USER_AGENT")),
        credentials_version=account.credentials_version,
        expires_at=TrustedDevice.expiry(),
    )
    return f"{account.user_id}:{token}"


def is_trusted(request, account: SchoolAccount) -> bool:
    raw = http(request).COOKIES.get(TRUSTED_COOKIE, "")
    user_id, _, token = raw.partition(":")
    if not token or user_id != str(account.user_id):
        return False
    device = TrustedDevice.objects.filter(
        user=account.user,
        token_hash=hash_token(token),
        expires_at__gt=timezone.now(),
        credentials_version=account.credentials_version,
    ).first()
    if device is None or not token_matches(token, device.token_hash):
        return False
    TrustedDevice.objects.filter(pk=device.pk).update(last_used_at=timezone.now())
    return True


def set_trusted_cookie(response, value: str) -> None:
    response.set_cookie(
        TRUSTED_COOKIE,
        value,
        max_age=TrustedDevice.DAYS * 86400,
        secure=settings.SESSION_COOKIE_SECURE,
        httponly=True,
        samesite="Lax",
    )

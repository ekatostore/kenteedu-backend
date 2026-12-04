"""Chat privacy, presence and quiet hours (C1).

- Read receipts and last seen are on for everyone until they turn them off in My profile.
  Turning one off also hides other people's from you (as on WhatsApp).
- Online / last seen come from the live connection: each ping (every 25 s) marks the person
  as seen. Someone seen in the last 70 seconds is online. The time is kept in the cache, and
  written to the database at most every five minutes so it survives a restart.
- Quiet hours (21:00–06:00 unless changed) hold phone, SMS and email notifications for chat.
  The bell still updates. Messages from the office (staff who see the whole school) still
  come through.
"""

from datetime import UTC, datetime, timedelta

from django.core.cache import cache
from django.utils import timezone

from .. import rules
from ..models import ChatPreference, ChatSettings
from . import common

SAVE_EVERY = timedelta(minutes=5)


def preference(account) -> ChatPreference:
    found = ChatPreference.objects.filter(account=account).first()
    return found if found is not None else ChatPreference(account=account)


def preferences_for(accounts) -> dict[int, ChatPreference]:
    """account pk → preference (the defaults for those who never changed anything)."""
    ids = [a.pk if hasattr(a, "pk") else a for a in accounts]
    saved = {p.account_id: p for p in ChatPreference.objects.filter(account_id__in=ids)}
    return {pk: saved.get(pk) or ChatPreference(account_id=pk) for pk in ids}


def save_preference(account, values: dict) -> ChatPreference:
    found, _ = ChatPreference.objects.get_or_create(account=account)
    for field in ("read_receipts", "last_seen", "quiet_hours", "quiet_start", "quiet_end"):
        if field in values:
            setattr(found, field, values[field])
    found.save()
    return found


def preference_data(found: ChatPreference) -> dict:
    return {
        "read_receipts": found.read_receipts,
        "last_seen": found.last_seen,
        "quiet_hours": found.quiet_hours,
        "quiet_start": found.quiet_start.strftime("%H:%M"),
        "quiet_end": found.quiet_end.strftime("%H:%M"),
    }


# --- presence -----------------------------------------------------------------------------------


def _key(school_pk: int, account_pk: int) -> str:
    return f"chat:seen:{school_pk}:{account_pk}"


def seen(school_pk: int, account_pk: int, *, now: datetime | None = None) -> None:
    """The person is here now (a live ping, or opening a conversation)."""
    now = now or timezone.now()
    key = _key(school_pk, account_pk)
    before = cache.get(key)
    cache.set(key, now.timestamp(), 60 * 60 * 24 * 30)
    saved = cache.get(f"{key}:saved")
    if saved is None or now.timestamp() - saved > SAVE_EVERY.total_seconds() or before is None:
        cache.set(f"{key}:saved", now.timestamp(), 60 * 60 * 24 * 30)
        updated = ChatPreference.objects.filter(account_id=account_pk).update(last_seen_at=now)
        if not updated:
            ChatPreference.objects.get_or_create(
                account_id=account_pk, defaults={"last_seen_at": now}
            )


def last_seen_at(school_pk: int, account_pk: int) -> datetime | None:
    value = cache.get(_key(school_pk, account_pk))
    if value is not None:
        return datetime.fromtimestamp(value, tz=UTC)
    found = ChatPreference.objects.filter(account_id=account_pk).first()
    return found.last_seen_at if found else None


def presence(school_pk: int, me, other) -> dict | None:
    """{"online": bool, "last_seen": time or None} for a direct conversation's other person,
    or None when either of you keeps last seen private."""
    prefs = preferences_for([me.pk, other.pk])
    if not prefs[me.pk].last_seen or not prefs[other.pk].last_seen:
        return None
    when = last_seen_at(school_pk, other.pk)
    if when is None:
        return {"online": False, "last_seen": None}
    online = (timezone.now() - when).total_seconds() <= rules.ONLINE_SECONDS
    return {"online": online, "last_seen": when}


# --- quiet hours --------------------------------------------------------------------------------


def quiet_now(found: ChatPreference, *, now: datetime | None = None) -> bool:
    if not found.quiet_hours:
        return False
    local = timezone.localtime(now or timezone.now()).time()
    return rules.in_quiet_hours(local, found.quiet_start, found.quiet_end)


def breaks_quiet(sender) -> bool:
    """Messages from the office (whole-school staff) still come through quiet hours."""
    return sender is not None and sender.role.kind == "staff" and common.whole_school(sender)


# --- the school's settings ----------------------------------------------------------------------


def settings_data(found: ChatSettings) -> dict:
    return {
        "retention_days": found.retention_days,
        "retention_choices": list(rules.RETENTION_CHOICES),
        "office_hours": found.office_hours,
        "link_previews": found.link_previews,
    }


def save_settings(values: dict) -> ChatSettings:
    found = ChatSettings.current()
    for field in ("retention_days", "office_hours", "link_previews"):
        if field in values:
            setattr(found, field, values[field])
    found.save()
    return found

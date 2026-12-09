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
    ids = [a.pk if hasattr(a, "pk") else a for a in accounts]
    saved = {p.account_id: p for p in ChatPreference.objects.filter(account_id__in=ids)}
    return {pk: saved.get(pk) or ChatPreference(account_id=pk) for pk in ids}


def save_preference(account, values: dict) -> ChatPreference:
    from . import wallpapers

    found, _ = ChatPreference.objects.get_or_create(account=account)
    if "wallpaper" in values:
        values["wallpaper"] = wallpapers.check_choice(account, values["wallpaper"])
    fields = (
        "read_receipts",
        "last_seen",
        "quiet_hours",
        "quiet_start",
        "quiet_end",
        "wallpaper",
        "wallpaper_dim",
    )
    for field in fields:
        if field in values:
            setattr(found, field, values[field])
    found.save()
    return found


def preference_data(found: ChatPreference) -> dict:
    from . import wallpapers

    return {
        "read_receipts": found.read_receipts,
        "last_seen": found.last_seen,
        "quiet_hours": found.quiet_hours,
        "quiet_start": found.quiet_start.strftime("%H:%M"),
        "quiet_end": found.quiet_end.strftime("%H:%M"),
        "wallpaper": found.wallpaper,
        "wallpaper_dim": found.wallpaper_dim,
        "wallpaper_photo": wallpapers.photo_info(found.account_id),
        "school_wallpaper": ChatSettings.current().default_wallpaper,
    }


def _key(school_pk: int, account_pk: int) -> str:
    return f"chat:seen:{school_pk}:{account_pk}"


def seen(school_pk: int, account_pk: int, *, now: datetime | None = None) -> None:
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
    prefs = preferences_for([me.pk, other.pk])
    if not prefs[me.pk].last_seen or not prefs[other.pk].last_seen:
        return None
    when = last_seen_at(school_pk, other.pk)
    if when is None:
        return {"online": False, "last_seen": None}
    online = (timezone.now() - when).total_seconds() <= rules.ONLINE_SECONDS
    return {"online": online, "last_seen": when}


def quiet_now(found: ChatPreference, *, now: datetime | None = None) -> bool:
    if not found.quiet_hours:
        return False
    local = timezone.localtime(now or timezone.now()).time()
    return rules.in_quiet_hours(local, found.quiet_start, found.quiet_end)


def breaks_quiet(sender) -> bool:
    return sender is not None and sender.role.kind == "staff" and common.whole_school(sender)


def settings_data(found: ChatSettings) -> dict:
    return {
        "retention_days": found.retention_days,
        "retention_choices": list(rules.RETENTION_CHOICES),
        "office_hours": found.office_hours,
        "link_previews": found.link_previews,
        "default_wallpaper": found.default_wallpaper,
        "wallpapers": list(rules.WALLPAPERS),
    }


def save_settings(values: dict) -> ChatSettings:
    found = ChatSettings.current()
    for field in ("retention_days", "office_hours", "link_previews", "default_wallpaper"):
        if field in values:
            setattr(found, field, values[field])
    found.save()
    return found

import logging
import re

from django.conf import settings
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.audit.services import record_event
from apps.core.errors import ApiError, Conflict

from .models import SenderId

logger = logging.getLogger(__name__)

MIN_LENGTH = 3
MAX_LENGTH = 11
CACHE_SECONDS = 300
CACHE_KEY = "sms-sender:{}"
_ALLOWED = re.compile(r"^[A-Za-z0-9 ]+$")

RESERVED = frozenset(
    {
        "MTN",
        "TELECEL",
        "VODAFONE",
        "AIRTELTIGO",
        "AT",
        "GLO",
        "NCA",
        "GES",
        "GOV",
        "GOVGH",
        "GHANAGOV",
        "MOE",
        "POLICE",
        "GHS",
        "ECG",
        "GRA",
        "NHIS",
        "BANK",
        "MOMO",
        "MOBILEMONEY",
        "PAYSTACK",
        "ARKESEL",
        "INFO",
        "ALERT",
        "SMS",
        "OTP",
        "VERIFY",
        "TEST",
        "ADMIN",
        "SCHOOL",
        "NOREPLY",
    }
)

_SHORT = {
    "SCHOOL": "SCH",
    "SCHOOLS": "SCH",
    "INTERNATIONAL": "INTL",
    "ACADEMY": "ACAD",
    "COLLEGE": "COL",
    "SENIOR": "SNR",
    "JUNIOR": "JNR",
    "SECONDARY": "SEC",
    "PREPARATORY": "PREP",
    "MONTESSORI": "MONT",
    "COMPLEX": "CPLX",
    "CHRISTIAN": "CHR",
    "METHODIST": "METH",
    "PRESBYTERIAN": "PRESBY",
    "CATHOLIC": "CATH",
    "ISLAMIC": "ISL",
    "MEMORIAL": "MEM",
}
_FILLER = {"THE", "OF", "AND", "&"}


def tidy(name: str) -> str:
    return " ".join((name or "").split())


def key_of(name: str) -> str:
    return tidy(name).replace(" ", "").upper()


def problem(name: str) -> str | None:
    if not MIN_LENGTH <= len(name) <= MAX_LENGTH:
        return f"Use {MIN_LENGTH} to {MAX_LENGTH} characters, spaces included."
    if not _ALLOWED.match(name):
        return "Use only letters, numbers and spaces."
    if not re.search(r"[A-Za-z]", name):
        return "Include at least one letter. Phones treat a number-only sender as a phone number."
    key = key_of(name)
    if key in RESERVED or key == key_of(platform_sender()) or key == key_of(settings.PRODUCT_NAME):
        return "That name is reserved. Use one that identifies your school."
    return None


def suggest(school_name: str) -> str:
    plain = re.sub(r"['’]", "", (school_name or "").upper())
    words = re.findall(r"[A-Z0-9]+", plain)
    words = [_SHORT.get(w, w) for w in words if w not in _FILLER]
    chosen = ""
    for word in words:
        attempt = f"{chosen} {word}".strip()
        if len(attempt) <= MAX_LENGTH:
            chosen = attempt
        elif not chosen:
            chosen = word[:MAX_LENGTH]
    return chosen if chosen and problem(chosen) is None else ""


def platform_sender() -> str:
    return settings.ARKESEL_SENDER_ID or ""


def sender_for(school_pk: int) -> str | None:
    key = CACHE_KEY.format(school_pk)
    cached = cache.get(key)
    if cached is not None:
        return cached or None
    found = (
        SenderId.objects.filter(
            school_id=school_pk, status=SenderId.Status.APPROVED, paused_at__isnull=True
        )
        .values_list("name", flat=True)
        .first()
    )
    cache.set(key, found or "", CACHE_SECONDS)
    return found or None


def _forget(school_pk: int) -> None:
    cache.delete(CACHE_KEY.format(school_pk))


def send_for_school(school, **kwargs):
    from apps.messaging.services import send_sms

    own = sender_for(school.pk)
    if not own:
        return send_sms(**kwargs)
    return send_sms(
        **kwargs,
        sender=own,
        on_sender_refused=lambda reason: pause(school.pk, own, reason),
    )


def pause(school_pk: int, name: str, reason: str) -> None:
    try:
        now = timezone.now()
        changed = SenderId.objects.filter(
            school_id=school_pk, name=name, status=SenderId.Status.APPROVED, paused_at__isnull=True
        ).update(paused_at=now, pause_reason=reason[:300], updated_at=now)
        _forget(school_pk)
        if not changed:
            return
        found = SenderId.objects.select_related("school").get(
            school_id=school_pk, status=SenderId.Status.APPROVED
        )
        logger.warning("Paused sender ID %s for school %s: %s", name, school_pk, reason)
        record_event(
            "sender_id.paused",
            target=found,
            actor_label="SMS sending",
            summary=f"Arkesel refused {name} for {found.school.name}: SMS go out as "
            f"{platform_sender()} until it's resumed",
            metadata={"reason": reason[:300]},
            using="default",
        )
        _tell_team(
            found,
            title=f"Sender ID {name} stopped working · {found.school.name}",
            body=f"Arkesel refused it: {reason[:200]}. The school's SMS go out as "
            f"{platform_sender()} until you resume it.",
        )
        _tell_school(
            found,
            title=f"Your SMS sender ID {name} is paused",
            body=f"The SMS provider refused {name}, so your messages are going out as "
            f"{platform_sender()} for now. KenteEdu has been told and will sort it out.",
        )
    except Exception:
        logger.exception("Couldn't pause sender ID %s for school %s", name, school_pk)


def _item(found: SenderId | None) -> dict | None:
    if found is None:
        return None
    return {
        "id": str(found.public_id),
        "name": found.name,
        "status": found.status,
        "status_label": found.get_status_display(),
        "purpose": found.purpose,
        "asked_at": found.created_at,
        "asked_by": found.requested_by_name,
        "decided_at": found.decided_at,
        "note": found.decision_note,
        "paused": found.paused_at is not None,
        "paused_at": found.paused_at,
    }


def overview(school) -> dict:
    rows = list(SenderId.objects.filter(school_id=school.pk).order_by("-created_at")[:20])
    current = next((r for r in rows if r.status == SenderId.Status.APPROVED), None)
    pending = next((r for r in rows if r.status == SenderId.Status.PENDING), None)
    last = rows[0] if rows else None
    declined = last if last is not None and last.status == SenderId.Status.REJECTED else None
    platform = platform_sender()
    return {
        "in_use": current.name if current is not None and current.in_use else platform,
        "platform_sender": platform,
        "own": _item(current),
        "request": _item(pending),
        "declined": _item(declined),
        "suggestion": suggest(school.name),
        "min_length": MIN_LENGTH,
        "max_length": MAX_LENGTH,
    }


def _invalid(message: str, code: str = "invalid") -> ApiError:
    return ApiError(message, code=code, extra={"name": [message]})


def ask(school, account, *, name: str, purpose: str = "", request=None) -> SenderId:
    name = tidy(name)
    reason = problem(name)
    if reason:
        raise _invalid(reason)
    key = key_of(name)
    rows = SenderId.objects.filter(school_id=school.pk)
    if rows.filter(status=SenderId.Status.PENDING).exists():
        raise Conflict(
            "You’ve already asked for a sender ID. Withdraw that request to ask for another.",
            code="request_pending",
        )
    if rows.filter(status=SenderId.Status.APPROVED, key=key).exists():
        raise _invalid("That’s already your sender ID.", code="already_yours")
    taken = (
        SenderId.objects.filter(
            key=key, status__in=[SenderId.Status.PENDING, SenderId.Status.APPROVED]
        )
        .exclude(school_id=school.pk)
        .exists()
    )
    if taken:
        raise _invalid("Another school uses that name. Try one closer to your school’s name.")
    user = account.user
    try:
        with transaction.atomic():
            found = SenderId.objects.create(
                school_id=school.pk,
                name=name,
                key=key,
                purpose=tidy(purpose)[:300],
                requested_by_name=user.full_name,
                requested_by_email=user.email or "",
            )
    except IntegrityError as error:
        raise Conflict(
            "You’ve already asked for a sender ID. Withdraw that request to ask for another.",
            code="request_pending",
        ) from error
    record_event(
        "sender_id.requested",
        actor=user,
        target=found,
        summary=f"Asked for the SMS sender ID {name}",
        request=request,
    )
    _tell_team(
        found,
        title=f"Sender ID request · {school.name}",
        body=f"{user.full_name} asks to send SMS as {name}. Register it on Arkesel, then "
        "approve it here.",
    )
    return found


def withdraw(school, account, *, request=None) -> None:
    now = timezone.now()
    found = SenderId.objects.filter(school_id=school.pk, status=SenderId.Status.PENDING).first()
    if found is None:
        raise Conflict("There’s no request waiting.", code="no_request")
    found.status = SenderId.Status.WITHDRAWN
    found.decided_at = now
    found.save(update_fields=["status", "decided_at", "updated_at"])
    record_event(
        "sender_id.withdrawn",
        actor=account.user,
        target=found,
        summary=f"Withdrew the request for the SMS sender ID {found.name}",
        request=request,
    )


def stop_using(school, account, *, request=None) -> None:
    found = SenderId.objects.filter(school_id=school.pk, status=SenderId.Status.APPROVED).first()
    if found is None:
        raise Conflict("The school doesn’t have its own sender ID.", code="no_sender_id")
    found.status = SenderId.Status.WITHDRAWN
    found.save(update_fields=["status", "updated_at"])
    _forget(school.pk)
    record_event(
        "sender_id.stopped",
        actor=account.user,
        target=found,
        summary=f"Stopped sending SMS as {found.name}; they go out as {platform_sender()}",
        request=request,
    )


def _decidable(found: SenderId) -> None:
    if found.status != SenderId.Status.PENDING:
        raise Conflict(
            f"This request is {found.get_status_display().lower()} already.", code="not_pending"
        )


def approve(found: SenderId, *, by, request=None) -> SenderId:
    _decidable(found)
    now = timezone.now()
    with transaction.atomic():
        SenderId.objects.filter(school_id=found.school_id, status=SenderId.Status.APPROVED).update(
            status=SenderId.Status.REPLACED, updated_at=now
        )
        found.status = SenderId.Status.APPROVED
        found.decided_at, found.decided_by = now, by
        found.paused_at, found.pause_reason = None, ""
        found.save()
    _forget(found.school_id)
    record_event(
        "sender_id.approved",
        actor=by,
        target=found,
        summary=f"Approved the SMS sender ID {found.name} for {found.school.name}",
        request=request,
    )
    _tell_school(
        found,
        title=f"Your SMS sender ID {found.name} is approved",
        body=f"From now on, parents and staff see {found.name} on the school’s text messages.",
    )
    return found


def reject(found: SenderId, *, by, note: str, request=None) -> SenderId:
    note = tidy(note)
    if len(note) < 3:
        raise ApiError(
            "Say why, so the school can ask for a better name.",
            code="invalid",
            extra={"note": ["Say why, so the school can ask for a better name."]},
        )
    _decidable(found)
    found.status = SenderId.Status.REJECTED
    found.decided_at, found.decided_by = timezone.now(), by
    found.decision_note = note[:300]
    found.save()
    record_event(
        "sender_id.rejected",
        actor=by,
        target=found,
        summary=f"Didn't approve the SMS sender ID {found.name} for {found.school.name}",
        request=request,
        metadata={"note": found.decision_note},
    )
    _tell_school(
        found,
        title=f"Your SMS sender ID {found.name} wasn’t approved",
        body=f"{found.decision_note} You can ask for another name in Settings → Integrations.",
    )
    return found


def resume(found: SenderId, *, by, request=None) -> SenderId:
    if found.status != SenderId.Status.APPROVED or found.paused_at is None:
        raise Conflict("This sender ID isn’t paused.", code="not_paused")
    found.paused_at, found.pause_reason = None, ""
    found.save(update_fields=["paused_at", "pause_reason", "updated_at"])
    _forget(found.school_id)
    record_event(
        "sender_id.resumed",
        actor=by,
        target=found,
        summary=f"Resumed the SMS sender ID {found.name} for {found.school.name}",
        request=request,
    )
    _tell_school(
        found,
        title=f"Your SMS sender ID {found.name} is working again",
        body=f"Parents and staff see {found.name} on the school’s text messages again.",
    )
    return found


def _notice_key(found: SenderId) -> str:
    paused = f":{int(found.paused_at.timestamp())}" if found.paused_at else ""
    return f"{found.public_id}:{found.status}{paused}"


def _tell_team(found: SenderId, *, title: str, body: str) -> None:
    from apps.console import roles
    from apps.console.selectors import staff_with_permission
    from apps.notifications.events import SENDER_ID_REQUEST
    from apps.notifications.services import notify
    from apps.tenancy.context import use_platform_database

    try:
        with use_platform_database():
            notify(
                SENDER_ID_REQUEST,
                recipients=[a.user for a in staff_with_permission(roles.SCHOOLS_MANAGE)],
                title=title,
                body=body,
                link=f"/sender-ids?status={found.status}",
                action_label="Review",
                target=found,
                dedupe_key=_notice_key(found),
            )
    except Exception:
        logger.exception("Couldn't tell the team about sender ID %s", found.pk)


def _tell_school(found: SenderId, *, title: str, body: str) -> None:
    from apps.communication.services import notify as notifier
    from apps.notifications.events import SENDER_ID_CHANGED
    from apps.tenancy.scope import school_scope

    try:
        with school_scope(found.school_id) as school:
            notifier.notify(
                school,
                SENDER_ID_CHANGED,
                accounts=notifier.staff_with("settings", "edit", whole_school=True),
                title=title,
                body=body,
                link="/settings/integrations",
                action_label="Open Integrations",
                dedupe=f"sender-id:{_notice_key(found)}",
                email=(title, f"{body}\n\nSee it in the school app: Settings → Integrations."),
            )
    except Exception:
        logger.exception("Couldn't tell school %s about sender ID %s", found.school_id, found.pk)

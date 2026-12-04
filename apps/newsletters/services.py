"""Writing, testing, scheduling and sending newsletters, and their stats.

The same functions serve a school (school = the request's school, in its database) and
KenteEdu (school = None, in the platform database). Sending is a background job
(tasks.deliver_newsletter) that works through the recipients 100 at a time; it can stop
and start again without sending anyone a second copy (each recipient is marked when it's
handed over, and each chunk has an idempotency key at Resend).
"""

import hashlib
import logging
import time
from contextlib import contextmanager
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db.models import Count, F, Q
from django.utils import timezone

from apps.audit.services import record_event
from apps.core.errors import ApiError, Conflict
from apps.messaging.errors import SendError
from apps.tenancy.context import atomic, on_commit, use_platform_database

from . import audience as aud
from . import blocks as b
from . import identity, transport, unsubscribe
from .models import Newsletter, NewsletterImage, NewsletterLink, NewsletterRecipient

logger = logging.getLogger(__name__)
MAX_SCHEDULE_DAYS = 90
MAX_TEST_ADDRESSES = 5
TESTS_PER_HOUR = 10
R = NewsletterRecipient.Status
HANDED_OVER = (R.SENT, R.DELIVERED, R.BOUNCED, R.COMPLAINED)


def _scope_key(school) -> str:
    return f"s{school.pk}" if school is not None else "p"


@contextmanager
def in_scope(scope: str):
    """Run against the database a scope names ("p", or "s<pk>"). Yields the School (or None)."""
    if scope == "p":
        with use_platform_database():
            yield None
        return
    from apps.tenancy import statuses
    from apps.tenancy.models import School
    from apps.tenancy.scope import school_scope

    try:
        pk = int(scope[1:])
    except ValueError:
        raise LookupError(scope) from None
    school = School.objects.filter(pk=pk).only("status", "database_status").first()
    if (
        school is None
        or school.status in (statuses.DRAFT, statuses.ARCHIVED)
        or school.database_status != statuses.DB_HEALTHY
    ):
        raise LookupError(scope)
    with school_scope(pk) as found:
        yield found


# --- writing ----------------------------------------------------------------------------------


def editable(newsletter: Newsletter) -> bool:
    return newsletter.status in (Newsletter.Status.DRAFT, Newsletter.Status.SCHEDULED)


def _text(data: dict, key: str, limit: int, label: str) -> str:
    value = data.get(key, "")
    value = value.strip() if isinstance(value, str) else ""
    if len(value) > limit:
        raise ApiError(
            f"{label} can be up to {limit} characters.",
            code="invalid",
            extra={key: [f"Up to {limit}."]},
        )
    return value


def _clean_audience(raw, school, account, *, sending: bool) -> dict:
    if school is None:
        return aud.clean_platform(raw, sending=sending)
    return aud.clean_school(raw, account, sending=sending)


def _images() -> set[str]:
    return {str(v) for v in NewsletterImage.objects.values_list("public_id", flat=True)}


def save(newsletter: Newsletter | None, data: dict, *, school, account=None, user, request=None):
    """Create or change a draft (or a scheduled one: it stays scheduled, checked again)."""
    if newsletter is not None and not editable(newsletter):
        raise Conflict(
            "A newsletter that’s been sent can’t be changed. Duplicate it instead.",
            code="not_editable",
        )
    subject = _text(data, "subject", 150, "The subject")
    title = _text(data, "title", 150, "The name") or subject or "Untitled newsletter"
    fields = {
        "title": title,
        "subject": subject,
        "preheader": _text(data, "preheader", 150, "The preview text"),
        "blocks": b.clean(data.get("blocks", []), images=_images()),
        "audience": _clean_audience(data.get("audience"), school, account, sending=False),
    }
    if newsletter is None:
        newsletter = Newsletter.objects.create(created_by=user, **fields)
    else:
        for key, value in fields.items():
            setattr(newsletter, key, value)
        if newsletter.status == Newsletter.Status.SCHEDULED:
            check_ready(newsletter, school, account)
        newsletter.save()
    record_event("newsletters.saved", actor=user, target=newsletter, summary=title, request=request)
    return newsletter


def check_ready(newsletter: Newsletter, school, account=None) -> None:
    if not transport.configured():
        raise Conflict(
            "Newsletters aren’t set up yet: KenteEdu needs to add the sending address "
            "(NEWSLETTER_FROM_EMAIL).",
            code="newsletters_off",
        )
    if not newsletter.subject:
        raise ApiError("Add a subject line.", code="invalid", extra={"subject": ["Add a subject."]})
    newsletter.blocks = b.clean(newsletter.blocks, images=_images(), sending=True)
    if not b.has_content(newsletter.blocks):
        raise ApiError(
            "Add some content first.", code="invalid", extra={"blocks": ["Add a block."]}
        )
    newsletter.audience = _clean_audience(newsletter.audience, school, account, sending=True)


def schedule(newsletter: Newsletter, when, *, school, account=None, user, request=None):
    if not editable(newsletter):
        raise Conflict("This newsletter has already gone out.", code="not_editable")
    now = timezone.now()
    if when is not None and timezone.is_naive(when):
        when = timezone.make_aware(when)
    if when is None or when < now + timedelta(minutes=2):
        raise ApiError(
            "Choose a time at least a few minutes from now.",
            code="invalid",
            extra={"scheduled_for": ["Later, please."]},
        )
    if when > now + timedelta(days=MAX_SCHEDULE_DAYS):
        raise ApiError(
            f"Schedule up to {MAX_SCHEDULE_DAYS} days ahead.",
            code="invalid",
            extra={"scheduled_for": ["Too far ahead."]},
        )
    check_ready(newsletter, school, account)
    newsletter.status, newsletter.scheduled_for = Newsletter.Status.SCHEDULED, when
    newsletter.sent_by = user
    newsletter.save()
    record_event(
        "newsletters.scheduled",
        actor=user,
        target=newsletter,
        summary=newsletter.title,
        request=request,
    )
    return newsletter


def unschedule(newsletter: Newsletter, *, user, request=None):
    if newsletter.status != Newsletter.Status.SCHEDULED:
        raise Conflict("This newsletter isn’t scheduled.", code="not_scheduled")
    newsletter.status, newsletter.scheduled_for = Newsletter.Status.DRAFT, None
    newsletter.save(update_fields=["status", "scheduled_for", "updated_at"])
    return newsletter


def _queue(school, newsletter: Newsletter) -> None:
    from .tasks import deliver_newsletter

    school_pk = school.pk if school is not None else None
    on_commit(lambda: deliver_newsletter.delay(school_pk, newsletter.pk))


def send_now(newsletter: Newsletter, *, school, account=None, user, request=None):
    with atomic():
        newsletter = Newsletter.objects.select_for_update().get(pk=newsletter.pk)
        if not editable(newsletter):
            raise Conflict("This newsletter has already gone out.", code="not_editable")
        check_ready(newsletter, school, account)
        newsletter.status = Newsletter.Status.SENDING
        newsletter.started_at, newsletter.sent_by = timezone.now(), user
        newsletter.save()
        record_event(
            "newsletters.sent",
            actor=user,
            target=newsletter,
            summary=newsletter.title,
            request=request,
        )
        _queue(school, newsletter)
    return newsletter


def duplicate(newsletter: Newsletter, *, user) -> Newsletter:
    return Newsletter.objects.create(
        title=f"Copy of {newsletter.title}"[:150],
        subject=newsletter.subject,
        preheader=newsletter.preheader,
        blocks=newsletter.blocks,
        audience=newsletter.audience,
        created_by=user,
    )


def delete(newsletter: Newsletter, *, user, request=None) -> None:
    if newsletter.status == Newsletter.Status.SENDING:
        raise Conflict("Wait until it’s finished sending.", code="sending")
    newsletter.deleted_by = user
    newsletter.delete()
    record_event(
        "newsletters.deleted",
        actor=user,
        target=newsletter,
        summary=newsletter.title,
        request=request,
    )


# --- preview, estimate and test -----------------------------------------------------------------


def preview(school, data: dict) -> dict:
    content = b.clean(data.get("blocks", []), images=_images())
    sender = identity.current(school)
    drawn = identity.render(
        sender,
        subject=_text(data, "subject", 150, "The subject"),
        preheader=_text(data, "preheader", 150, "The preview text"),
        content=content,
        kind="parent" if school is not None else "admin",
        label="your school",
    )
    html, text = drawn.for_person("#")
    return {"html": html, "text": text, "from": sender.from_email, "reply_to": sender.reply_to}


def estimate(school, raw, account=None) -> dict:
    audience = _clean_audience(raw, school, account, sending=False)
    key = (
        "newsletters:estimate:"
        + hashlib.sha256(repr((_scope_key(school), sorted(audience.items()))).encode()).hexdigest()
    )
    found = cache.get(key)
    if found is not None:
        return found
    people = aud.platform_people(audience) if school is None else aud.school_people(audience)
    gone = unsubscribe.suppressed()
    result = {
        "people": sum(1 for p in people if p.email not in gone),
        "unsubscribed": sum(1 for p in people if p.email in gone),
        "parents": sum(1 for p in people if p.kind == "parent" and p.email not in gone),
        "staff": sum(1 for p in people if p.kind == "staff" and p.email not in gone),
        "schools": aud.platform_schools(audience).count() if school is None else None,
    }
    cache.set(key, result, 120)
    return result


def _clean_addresses(raw) -> list[str]:
    from django.core.exceptions import ValidationError
    from django.core.validators import validate_email

    if not isinstance(raw, list) or not raw:
        raise ApiError("Add an email address.", code="invalid", extra={"to": ["Add an address."]})
    if len(raw) > MAX_TEST_ADDRESSES:
        raise ApiError(
            f"Send tests to up to {MAX_TEST_ADDRESSES} addresses.",
            code="invalid",
            extra={"to": ["Too many."]},
        )
    clean = []
    for value in raw:
        value = value.strip().lower() if isinstance(value, str) else ""
        try:
            validate_email(value)
        except ValidationError:
            raise ApiError(
                f"“{value}” isn’t an email address.",
                code="invalid",
                extra={"to": ["Check the addresses."]},
            ) from None
        clean.append(value)
    return list(dict.fromkeys(clean))


def send_test(newsletter: Newsletter, to, *, school, user) -> list[str]:
    """A copy marked [Test], to a few addresses. Not counted in the stats."""
    if not transport.configured():
        check_ready(newsletter, school)  # raises newsletters_off
    addresses = _clean_addresses(to)
    if not newsletter.subject:
        raise ApiError("Add a subject line.", code="invalid", extra={"subject": ["Add a subject."]})
    content = b.clean(newsletter.blocks, images=_images())
    if not b.has_content(content):
        raise ApiError(
            "Add some content first.", code="invalid", extra={"blocks": ["Add a block."]}
        )
    counter = f"newsletters:tests:{_scope_key(school)}:{newsletter.pk}"
    cache.add(counter, 0, 3600)
    if cache.incr(counter) > TESTS_PER_HOUR:
        raise ApiError(
            "That’s a lot of tests. Try again in an hour.", code="rate_limited", status=429
        )
    sender = identity.current(school)
    drawn = identity.render(
        sender,
        subject=f"[Test] {newsletter.subject}",
        preheader=newsletter.preheader,
        content=content,
        kind="test",
    )
    school_pk = school.pk if school is not None else None
    emails = []
    for address in addresses:
        link = unsubscribe.url(unsubscribe.test_token(school_pk, address))
        html, text = drawn.for_person(link)
        emails.append(
            transport.Email(
                to=address,
                subject=drawn.subject,
                html=html,
                text=text,
                from_email=sender.from_email,
                reply_to=sender.reply_to,
            )
        )
    try:
        transport.send(
            emails, key=f"nl-test:{_scope_key(school)}:{newsletter.public_id}:{time.time_ns()}"
        )
    except SendError as error:
        raise ApiError(
            "The test couldn’t be sent just now. Try again in a minute.",
            code="send_failed",
            status=503,
        ) from error
    return addresses


# --- sending ------------------------------------------------------------------------------------


def _build_recipients(newsletter: Newsletter, school) -> None:
    people = (
        aud.platform_people(newsletter.audience)
        if school is None
        else aud.school_people(newsletter.audience)
    )
    gone = unsubscribe.suppressed()
    rows = [
        NewsletterRecipient(
            newsletter=newsletter,
            email=person.email,
            name=person.name[:150],
            kind=person.kind,
            label=person.label[:150],
            status=R.SKIPPED if person.email in gone else R.QUEUED,
        )
        for person in people
    ]
    NewsletterRecipient.objects.bulk_create(rows, batch_size=500, ignore_conflicts=True)
    newsletter.recipient_count = newsletter.recipients.filter(status=R.QUEUED).count()
    newsletter.save(update_fields=["recipient_count", "updated_at"])


def deliver(newsletter: Newsletter, school) -> int:
    """Hand the waiting recipients to Resend. Returns how many were handed over now."""
    if newsletter.status != Newsletter.Status.SENDING:
        return 0
    if not newsletter.recipients.exists():
        _build_recipients(newsletter, school)
    sender = identity.current(school)
    school_pk = school.pk if school is not None else None
    scope = _scope_key(school)
    drawn: dict[tuple[str, str], identity.Rendered] = {}
    handed = 0
    while True:
        chunk = list(
            newsletter.recipients.filter(status=R.QUEUED).order_by("pk")[: transport.BATCH_SIZE]
        )
        if not chunk:
            break
        emails = []
        for person in chunk:
            look = (person.kind, person.label)
            if look not in drawn:
                drawn[look] = identity.render(
                    sender,
                    subject=newsletter.subject,
                    preheader=newsletter.preheader,
                    content=newsletter.blocks,
                    kind=person.kind,
                    label=person.label,
                )
            link = unsubscribe.url(unsubscribe.token(school_pk, person.pk))
            html, text = drawn[look].for_person(link)
            emails.append(
                transport.Email(
                    to=person.email,
                    subject=newsletter.subject,
                    html=html,
                    text=text,
                    from_email=sender.from_email,
                    reply_to=sender.reply_to,
                    headers={
                        "List-Unsubscribe": f"<{link}>",
                        "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
                    },
                    tags={"kd_scope": scope, "kd_newsletter": newsletter.public_id.hex},
                )
            )
        key = f"nl:{scope}:{newsletter.public_id.hex}:{chunk[0].pk}-{chunk[-1].pk}"
        now = timezone.now()
        try:
            ids = transport.send(emails, key=key)
        except SendError as error:
            if error.retryable:
                raise  # the job tries again later and carries on from here
            for person in chunk:
                person.status, person.error = R.FAILED, str(error)[:300]
            NewsletterRecipient.objects.bulk_update(chunk, ["status", "error"])
            logger.error("Newsletter %s chunk %s not sent: %s", newsletter.pk, key, error)
            continue
        for person, message_id in zip(chunk, ids, strict=True):
            person.status, person.message_id, person.sent_at = R.SENT, message_id, now
        NewsletterRecipient.objects.bulk_update(chunk, ["status", "message_id", "sent_at"])
        handed += len(chunk)
        if transport.uses_resend():
            time.sleep(settings.NEWSLETTER_BATCH_PAUSE_MS / 1000)  # Resend's requests per second
    newsletter.status, newsletter.sent_at = Newsletter.Status.SENT, timezone.now()
    newsletter.save(update_fields=["status", "sent_at", "updated_at"])
    return handed


def send_due(school, *, now=None) -> int:
    """Scheduled newsletters whose time has come (Celery beat, every minute)."""
    now = now or timezone.now()
    due = list(
        Newsletter.objects.filter(
            status=Newsletter.Status.SCHEDULED, scheduled_for__lte=now
        ).values_list("pk", flat=True)
    )
    for pk in due:
        with atomic():
            updated = Newsletter.objects.filter(pk=pk, status=Newsletter.Status.SCHEDULED).update(
                status=Newsletter.Status.SENDING, started_at=now
            )
            if updated:
                _queue(school, Newsletter(pk=pk))
    # A send whose job gave up (Resend down for a long while) carries on, at most every half
    # hour. Copies already handed over are marked, and chunks have keys: nobody gets two.
    stuck = Newsletter.objects.filter(
        status=Newsletter.Status.SENDING, started_at__lt=now - timedelta(minutes=30)
    ).values_list("pk", flat=True)
    for pk in stuck:
        if cache.add(f"newsletters:resume:{_scope_key(school)}:{pk}", 1, 30 * 60):
            _queue(school, Newsletter(pk=pk))
    return len(due)


# --- stats ---------------------------------------------------------------------------------------


def counts(queryset) -> dict:
    """Stats for each newsletter in a queryset, in one query: {pk: {...}}."""
    rows = queryset.annotate(
        n_sent=Count("recipients", filter=Q(recipients__status__in=HANDED_OVER)),
        n_delivered=Count(
            "recipients", filter=Q(recipients__status__in=(R.DELIVERED, R.COMPLAINED))
        ),
        n_opened=Count("recipients", filter=Q(recipients__opened_at__isnull=False)),
        n_clicked=Count("recipients", filter=Q(recipients__clicked_at__isnull=False)),
        n_bounced=Count("recipients", filter=Q(recipients__status=R.BOUNCED)),
        n_complained=Count("recipients", filter=Q(recipients__status=R.COMPLAINED)),
        n_failed=Count("recipients", filter=Q(recipients__status=R.FAILED)),
        n_skipped=Count("recipients", filter=Q(recipients__status=R.SKIPPED)),
        n_waiting=Count("recipients", filter=Q(recipients__status=R.QUEUED)),
        n_unsubscribed=Count("recipients", filter=Q(recipients__unsubscribed_at__isnull=False)),
    ).values(
        "pk",
        "n_sent",
        "n_delivered",
        "n_opened",
        "n_clicked",
        "n_bounced",
        "n_complained",
        "n_failed",
        "n_skipped",
        "n_waiting",
        "n_unsubscribed",
    )
    result = {}
    for row in rows:
        pk = row.pop("pk")
        stats = {key[2:]: value for key, value in row.items()}
        base = stats["delivered"] or stats["sent"]
        stats["open_rate"] = round(stats["opened"] / base, 3) if base else None
        stats["click_rate"] = round(stats["clicked"] / base, 3) if base else None
        result[pk] = stats
    return result


def top_links(newsletter: Newsletter, limit: int = 10) -> list[dict]:
    return [
        {"url": link.url, "clicks": link.clicks}
        for link in NewsletterLink.objects.filter(newsletter=newsletter).order_by("-clicks")[:limit]
    ]


def count_click(newsletter_id: int, url: str) -> None:
    url_hash = hashlib.sha256(url.encode()).hexdigest()
    link, created = NewsletterLink.objects.get_or_create(
        newsletter_id=newsletter_id, url_hash=url_hash, defaults={"url": url, "clicks": 1}
    )
    if not created:
        NewsletterLink.objects.filter(pk=link.pk).update(clicks=F("clicks") + 1)


def summary(newsletter: Newsletter, school) -> list[str]:
    return (
        aud.platform_summary(newsletter.audience)
        if school is None
        else aud.school_summary(newsletter.audience)
    )

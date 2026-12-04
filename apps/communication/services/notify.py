"""School notifications (screen 07/03): the bell, plus SMS and email, following each person's
"My notification settings". Uses the shared Notification model, in the school's database.
From P1 there's a fourth channel, push (phone notifications to the installed app), which
follows in-app unless the person chooses otherwise.

    notify(school, events.RESULTS_SUBMITTED, accounts=approvers, title="…", body="…",
           link="/exams/approval", dedupe="sheet:<id>")
"""

from dataclasses import dataclass

from django.db.models import Q
from django.utils import timezone

from apps.access import permissions as catalogue
from apps.access.models import SchoolAccount
from apps.notifications.events import SCHOOL_CATEGORIES, SCHOOL_EVENTS, Channels
from apps.notifications.models import Notification, NotificationPreference
from apps.tenancy.context import on_commit


@dataclass
class Delivery:
    in_app: int = 0
    sms: int = 0
    email: int = 0
    push: int = 0


@dataclass(frozen=True)
class SchoolChannels:
    in_app: bool
    email: bool
    sms: bool
    push: bool


def channels_for(user, event: str) -> SchoolChannels:
    info = SCHOOL_EVENTS[event]
    found = NotificationPreference.objects.filter(user=user, event=event).first()
    if found is None:
        chosen = info.defaults
        push = chosen.in_app
    else:
        chosen = Channels(found.in_app, found.email, found.sms)
        push = found.in_app if found.push is None else found.push
    return SchoolChannels(
        in_app=chosen.in_app,
        email=chosen.email and "email" not in info.locked,
        sms=chosen.sms and "sms" not in info.locked,
        push=push and "push" not in info.locked,
    )


# Pushes that should wake the phone at once (the rest wait for a good moment).
URGENT_EVENTS = frozenset(
    {
        "attendance.student_absent",
        "students.bus_boarding",
        "students.hostel_exeat",
        "students.clinic_visit",
        "students.discipline_shared",
        "system.hostel_late",
        "system.hostel_roll_absent",
        "communication.message",
        "system.support_request",
    }
)
PUSH_CHUNK = 100  # accounts per background job


def push_to(
    school, event: str, account_ids: list[int], *, title: str, body: str, link: str, key: str
) -> int:
    """Queue phone notifications (after commit) for accounts already chosen for this event.
    The tag makes a newer push replace an older one about the same thing (a chat)."""
    from ..tasks import send_push
    from . import push as web_push

    if not account_ids or not web_push.available():
        return 0
    data = web_push.payload(school, title=title, body=body, link=link, tag=link or event)
    urgency = "high" if event in URGENT_EVENTS else "normal"
    for index in range(0, len(account_ids), PUSH_CHUNK):
        chunk = account_ids[index : index + PUSH_CHUNK]
        on_commit(lambda c=chunk: send_push.delay(school.pk, c, data, key, urgency))
    return len(account_ids)


def wants_push(accounts, event: str) -> list[int]:
    """The accounts whose settings say push for this event (one query)."""
    info = SCHOOL_EVENTS[event]
    if "push" in info.locked:
        return []
    accounts = [a for a in accounts if a is not None]
    saved = {
        p.user_id: p
        for p in NotificationPreference.objects.filter(
            user_id__in=[a.user_id for a in accounts], event=event
        )
    }
    chosen = []
    for account in accounts:
        found = saved.get(account.user_id)
        if found is None:
            on = info.defaults.in_app
        else:
            on = found.in_app if found.push is None else found.push
        if on:
            chosen.append(account.pk)
    return chosen


def notify(
    school,
    event: str,
    *,
    accounts,
    title: str,
    body: str = "",
    link: str = "",
    action_label: str = "",
    dedupe: str = "",
    sms_text: str | None = None,
    email: tuple[str, str] | None = None,
    in_app_only: bool = False,
) -> Delivery:
    """email: (subject, text) for the plain school email template. in_app_only: the bell only,
    no phone, SMS or email (chat quiet hours)."""
    from apps.access.tasks import send_school_email, send_school_sms

    info = SCHOOL_EVENTS[event]
    pushes: list[int] = []
    delivery = Delivery()
    live: list[int] = []
    subject, text = email if email else ("", "")
    for account in accounts:
        if account is None or account.status != SchoolAccount.Status.ACTIVE:
            continue
        user = account.user
        channels = channels_for(user, event)
        if in_app_only:
            channels = SchoolChannels(in_app=channels.in_app, email=False, sms=False, push=False)
        key = f"notify:{event}:{dedupe or timezone.now().timestamp()}:{user.pk}"
        if channels.in_app:
            values = {
                "event": event,
                "category": info.category,
                "title": title[:200],
                "body": body[:500],
                "link": link,
                "action_label": action_label,
            }
            if dedupe:
                Notification.objects.get_or_create(
                    recipient=user, dedupe_key=f"{event}:{dedupe}", defaults=values
                )
            else:
                Notification.objects.create(recipient=user, **values)
            delivery.in_app += 1
            live.append(account.pk)
        if channels.push:
            pushes.append(account.pk)
        if channels.sms and sms_text and user.phone:
            delivery.sms += 1
            on_commit(
                lambda to=user.phone, k=key: send_school_sms.delay(
                    school.pk, [to], sms_text, f"notification.{event}", f"{k}:sms", False
                )
            )
        if channels.email and email and user.email:
            delivery.email += 1
            on_commit(
                lambda to=user.email, k=key: send_school_email.delay(
                    school.pk,
                    [to],
                    "school_message",
                    {"subject": subject, "text": text, "school_name": school.name},
                    f"notification.{event}",
                    f"{k}:email",
                )
            )
    if live:
        from apps.live.push import push

        push(school, live, {"kind": "notification", "event": event})
    delivery.push = push_to(
        school,
        event,
        pushes,
        title=title,
        body=body,
        link=link,
        key=f"notify:{event}:{dedupe or timezone.now().timestamp()}",
    )
    return delivery


def tell_family(
    school,
    event: str,
    student,
    *,
    title: str,
    body: str = "",
    link: str = "",
    dedupe: str,
    sms_text: str | None = None,
    purpose: str = "family",
) -> int:
    """A record shared with a student's family: every guardian with a portal account (their
    chosen channels; `sms_text` offers the SMS). When `sms_text` is given and no guardian
    can sign in, the primary guardian gets it by SMS anyway. Returns how many were told."""
    from apps.access.tasks import send_school_sms
    from apps.attendance.services import primary_guardians
    from apps.people.models import StudentGuardian
    from apps.tenancy.context import on_commit

    accounts = [
        link.guardian.account
        for link in StudentGuardian.objects.select_related(
            "guardian__account__user", "guardian__account__role"
        ).filter(student=student)
        if link.guardian.account_id and link.guardian.account.status == SchoolAccount.Status.ACTIVE
    ]
    if accounts:
        notify(
            school,
            event,
            accounts=accounts,
            title=title,
            body=body,
            link=link,
            dedupe=dedupe,
            sms_text=sms_text,
            email=(title, f"{body}\n\nOpen the school app for details." if body else title),
        )
        return len(accounts)
    if not sms_text:
        return 0
    found = primary_guardians([student.pk]).get(student.pk)
    if found is None:
        return 0
    to = found.guardian.phone
    on_commit(lambda: send_school_sms.delay(school.pk, [to], sms_text, purpose, dedupe, False))
    return 1


def staff_with(module: str, action: str, *, whole_school: bool = False):
    """Active staff accounts whose role (with their own tweaks) allows module.action."""
    accounts = SchoolAccount.objects.select_related("role", "user").filter(
        status=SchoolAccount.Status.ACTIVE, role__kind="staff"
    )
    if whole_school:
        accounts = accounts.filter(Q(role__data_scope="all") | Q(role__is_system=True))
    return [a for a in accounts if action in a.permission_map().get(module, [])]


# --- the centre and settings -------------------------------------------------------------------


def events_for(account, enabled_modules) -> list[str]:
    kind = account.role.kind
    return [
        key
        for key, info in SCHOOL_EVENTS.items()
        if kind in info.audiences
        and (
            info.module is None
            or catalogue.module_enabled(_module_key(info.module), enabled_modules)
        )
    ]


def _module_key(optional: str) -> str:
    """The catalogue module for an optional-module id ("messaging" → "messages")."""
    return next((m.key for m in catalogue.MODULES if m.optional == optional), optional)


def preferences(account, enabled_modules) -> list[dict]:
    rows = []
    for event in events_for(account, enabled_modules):
        info = SCHOOL_EVENTS[event]
        channels = channels_for(account.user, event)
        rows.append(
            {
                "event": event,
                "label": info.label,
                "category": info.category,
                "category_label": SCHOOL_CATEGORIES[info.category],
                "in_app": channels.in_app,
                "sms": channels.sms,
                "email": channels.email,
                "push": channels.push,
                "locked": sorted(info.locked),
            }
        )
    return rows


def save_preferences(account, changes: list[dict], enabled_modules) -> None:
    allowed = set(events_for(account, enabled_modules))
    for change in changes:
        if change["event"] not in allowed:
            continue
        info = SCHOOL_EVENTS[change["event"]]
        values = {
            "in_app": change["in_app"],
            "sms": change["sms"] and "sms" not in info.locked,
            "email": change["email"] and "email" not in info.locked,
        }
        if change.get("push") is not None:  # older apps don't send it: keep what's saved
            values["push"] = change["push"] and "push" not in info.locked
        NotificationPreference.objects.update_or_create(
            user=account.user, event=change["event"], defaults=values
        )


def mine(account):
    return Notification.objects.filter(
        recipient=account.user, event__in=list(SCHOOL_EVENTS)
    ).order_by("-created_at")


def unread_counts(account) -> dict:
    unread = mine(account).filter(read_at__isnull=True)
    return {
        "total": unread.count(),
        "by_category": {c: unread.filter(category=c).count() for c in SCHOOL_CATEGORIES},
    }


def mark_read(account, notification_id=None) -> int:
    now = timezone.now()
    queryset = mine(account).filter(read_at__isnull=True)
    if notification_id is not None:
        queryset = queryset.filter(public_id=notification_id)
    return queryset.update(read_at=now, updated_at=now)

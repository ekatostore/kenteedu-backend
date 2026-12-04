"""notify(): in-app notifications plus email and SMS, following each person's preferences.

    notify(
        events.NEW_ONBOARDING_REQUEST,
        recipients=users,
        title="New onboarding request · Accra Grace Academy",
        body="Kwabena Asiedu (Head teacher) · 500 – 999 students · Yearly plan",
        link="/onboarding/requests/<uuid>", action_label="View request",
        target=request_obj, dedupe_key=request_obj.reference,
        email=EmailSpec(template="onboarding_team_alert",
                        context_builder="apps.onboarding.tasks.team_alert_context",
                        builder_kwargs={"pk": request_obj.pk}),
        sms_text="New request: Accra Grace Academy (REQ-2026-0148)",
    )

In-app rows are written straight away; email and SMS are separate background jobs per
person (retried on their own, sent once thanks to their idempotency keys).
"""

from collections.abc import Iterable
from dataclasses import dataclass, field

from django.db import transaction

from apps.messaging.tasks import send_email_task, send_sms_task

from .events import EVENTS, Channels
from .models import Notification, NotificationPreference


@dataclass(frozen=True)
class EmailSpec:
    template: str
    context_builder: str
    builder_kwargs: dict = field(default_factory=dict)
    reply_to: list[str] | None = None


@dataclass
class Delivery:
    in_app: int = 0
    email: int = 0
    sms: int = 0

    @property
    def people(self) -> int:
        return self.in_app

    def describe(self) -> str:
        """'In-app to 3 people · email to 2 · SMS to 1'"""
        parts = [f"In-app to {self.in_app} {'person' if self.in_app == 1 else 'people'}"]
        if self.email:
            parts.append(f"email to {self.email}")
        if self.sms:
            parts.append(f"SMS to {self.sms}")
        return " · ".join(parts)


def channels_for(user, event: str) -> Channels:
    preference = NotificationPreference.objects.filter(user=user, event=event).first()
    if preference is None:
        return EVENTS[event].defaults
    return Channels(preference.in_app, preference.email, preference.sms)


def notify(
    event: str,
    *,
    recipients: Iterable,
    title: str,
    body: str = "",
    link: str = "",
    action_label: str = "",
    target=None,
    dedupe_key: str = "",
    email: EmailSpec | None = None,
    sms_text: str | None = None,
) -> Delivery:
    info = EVENTS[event]
    delivery = Delivery()
    target_type = target._meta.label_lower if target is not None else ""
    target_id = str(target.pk) if target is not None else ""
    jobs = []

    for user in recipients:
        channels = channels_for(user, event)
        key = f"notify:{event}:{dedupe_key or target_id}:{user.pk}"
        if channels.in_app:
            values = {
                "event": event,
                "category": info.category,
                "title": title[:200],
                "body": body[:500],
                "link": link,
                "action_label": action_label,
                "target_type": target_type,
                "target_id": target_id,
            }
            if dedupe_key:
                Notification.objects.get_or_create(
                    recipient=user, dedupe_key=f"{event}:{dedupe_key}", defaults=values
                )
            else:
                Notification.objects.create(recipient=user, **values)
            delivery.in_app += 1
        if channels.email and email is not None and user.email:
            delivery.email += 1
            jobs.append(
                lambda user=user, key=key: send_email_task.delay(
                    to=[user.email],
                    template=email.template,
                    context_builder=email.context_builder,
                    builder_kwargs=email.builder_kwargs,
                    purpose=f"notification.{event}",
                    idempotency_key=f"{key}:email",
                    reply_to=email.reply_to,
                )
            )
        if channels.sms and sms_text and user.phone:
            delivery.sms += 1
            jobs.append(
                lambda user=user, key=key: send_sms_task.delay(
                    to=[user.phone],
                    message=sms_text,
                    purpose=f"notification.{event}",
                    idempotency_key=f"{key}:sms",
                )
            )

    for job in jobs:
        transaction.on_commit(job)
    return delivery


def set_preferences(user, changes: dict[str, Channels]) -> None:
    for event, channels in changes.items():
        NotificationPreference.objects.update_or_create(
            user=user,
            event=event,
            defaults={"in_app": channels.in_app, "email": channels.email, "sms": channels.sms},
        )

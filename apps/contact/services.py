import random

from django.db import transaction
from django.http import HttpRequest
from django.utils import timezone

from apps.audit.services import client_ip, record_event, user_agent
from apps.core.models import format_reference, next_reference

from .models import ContactMessage


def decoy_reference() -> str:
    return format_reference("MSG", timezone.localdate().year, random.randint(1000, 9999))  # noqa: S311


def create_contact_message(data: dict, *, request: HttpRequest | None = None) -> ContactMessage:
    channel, reply_to = data["reply_to"]
    with transaction.atomic():
        message = ContactMessage.objects.create(
            reference=next_reference("MSG"),
            full_name=data["full_name"],
            reply_channel=channel,
            reply_to=reply_to,
            school_name=data.get("school_name", ""),
            topic=data["topic"],
            message=data["message"],
            ip_address=client_ip(request),
            user_agent=user_agent(request),
        )
        record_event(
            "contact_message.created",
            target=message,
            actor_label="Website visitor",
            summary=f"Message from {message.full_name} about {message.get_topic_display()}",
            request=request,
            metadata={"reference": message.reference, "topic": message.topic},
        )
        transaction.on_commit(lambda: _queue_alert(message.pk))
    return message


def _queue_alert(pk: int) -> None:
    from .tasks import notify_team

    notify_team.delay(pk)

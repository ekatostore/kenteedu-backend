"""Create a join request: save it, log it, and queue the confirmation and team alert."""

import random
from datetime import timedelta

from django.db import transaction
from django.http import HttpRequest
from django.utils import timezone

from apps.audit.services import client_ip, record_event, user_agent
from apps.core.models import format_reference, next_reference

from .models import OnboardingRequest

# A second identical request within this window returns the first one's reference
# instead of creating a duplicate (people double-click, or resend after a slow network).
DUPLICATE_WINDOW = timedelta(hours=24)
CONFIRMATION_CHANNELS = ["sms", "email"]


def decoy_reference() -> str:
    """For bots: looks real, matches nothing."""
    return format_reference("REQ", timezone.localdate().year, random.randint(1000, 9999))  # noqa: S311


def find_recent_duplicate(data: dict) -> OnboardingRequest | None:
    return (
        OnboardingRequest.objects.filter(
            contact_email=data["contact"]["email"],
            school_name__iexact=data["school"]["name"],
            created_at__gte=timezone.now() - DUPLICATE_WINDOW,
        )
        .order_by("-created_at")
        .first()
    )


def create_onboarding_request(data: dict, *, request: HttpRequest | None = None):
    """Returns (onboarding_request, created)."""
    duplicate = find_recent_duplicate(data)
    if duplicate is not None:
        return duplicate, False

    school, contact, needs, call = data["school"], data["contact"], data["needs"], data["call"]
    with transaction.atomic():
        onboarding_request = OnboardingRequest.objects.create(
            reference=next_reference("REQ"),
            school_name=school["name"],
            school_type=school["type"],
            region=school["region"],
            city=school["city"],
            student_band=school["student_band"],
            campuses=school["campuses"],
            website=school.get("website", ""),
            contact_name=contact["full_name"],
            contact_role=contact["role"],
            contact_phone=contact["phone"],
            contact_email=contact["email"],
            whatsapp_ok=contact.get("whatsapp_ok", False),
            plan=needs["plan"],
            optional_modules=needs.get("optional_modules", []),
            current_system=needs.get("current_system", ""),
            start_term=needs.get("start_term", ""),
            contact_method=call["method"],
            preferred_date=call.get("preferred_date"),
            preferred_time=call["preferred_time"],
            notes=call.get("notes", ""),
            consent_at=timezone.now(),
            ip_address=client_ip(request),
            user_agent=user_agent(request),
        )
        record_event(
            "onboarding_request.created",
            target=onboarding_request,
            actor_label="Website visitor",
            summary=f"Request submitted from the website by {onboarding_request.contact_name}",
            request=request,
            metadata={"reference": onboarding_request.reference},
        )
        transaction.on_commit(lambda: _queue_messages(onboarding_request.pk))
    return onboarding_request, True


def _queue_messages(pk: int) -> None:
    from . import tasks

    tasks.send_confirmation_sms.delay(pk)
    tasks.send_confirmation_email.delay(pk)
    tasks.notify_team.delay(pk)

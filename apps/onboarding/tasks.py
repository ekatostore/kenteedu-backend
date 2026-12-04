"""Background jobs for join requests: confirm to the school, alert the platform team, and
confirm booked demos. Each records what it did in the request's activity (audit log)."""

import logging

from celery import shared_task
from django.conf import settings
from django.utils import timezone

from apps.audit.services import SYSTEM, record_event
from apps.console import roles
from apps.console.selectors import staff_with_permission
from apps.console.services.platform_settings import alert_emails
from apps.core.ghana import mask_ghana_phone
from apps.messaging.errors import SendError, retry_delay
from apps.messaging.services import send_email, send_sms
from apps.messaging.tasks import send_email_task, send_sms_task
from apps.notifications import events
from apps.notifications.services import EmailSpec, notify

from . import options
from .messages import (
    campuses_phrase,
    confirmation_sms,
    demo_sms,
    first_name,
    next_contact_sentence,
    time_of_day_phrase,
)
from .models import Demo, OnboardingRequest

logger = logging.getLogger(__name__)

MAX_RETRIES = 6


def _retry_or_log(task, error: SendError, what: str) -> None:
    """Retry later when it could work; otherwise log it (the message log has the details)."""
    if error.retryable and task.request.retries < MAX_RETRIES:
        raise task.retry(exc=error, countdown=retry_delay(task.request.retries)) from error
    logger.error("%s not sent: %s", what, error)


def _load(pk: int) -> OnboardingRequest | None:
    request = OnboardingRequest.all_objects.filter(pk=pk).first()
    if request is None:
        logger.warning("Onboarding request %s no longer exists; nothing to send.", pk)
    return request


def _system_event(request: OnboardingRequest, action: str, summary: str) -> None:
    record_event(action, target=request, actor_label=SYSTEM, summary=summary)


# --- email contexts (also used as context builders by apps.messaging.tasks) -------------------


def email_context(request: OnboardingRequest) -> dict:
    return {
        "request": request,
        "first_name": first_name(request.contact_name),
        "next_contact_sentence": next_contact_sentence(request),
        "school_type": options.label(options.SCHOOL_TYPES, request.school_type),
        "student_band": options.label(options.STUDENT_BANDS, request.student_band),
        "campuses": campuses_phrase(request.campuses),
        "role": options.label(options.CONTACT_ROLES, request.contact_role),
        "plan": options.label(options.PLAN_CHOICES, request.plan),
        "current_system": options.label(options.CURRENT_SYSTEMS, request.current_system),
        "start_term": options.label(options.START_TERMS, request.start_term),
        "contact_method": options.label(options.CONTACT_METHODS, request.contact_method),
        "preferred_time": time_of_day_phrase(
            options.label(options.CALL_TIMES, request.preferred_time)
        ),
        "modules": request.optional_module_labels,
    }


def console_link(request: OnboardingRequest) -> str:
    return f"/onboarding/requests/{request.public_id}"


def team_alert_context(pk: int) -> dict | None:
    request = OnboardingRequest.all_objects.filter(pk=pk).first()
    if request is None:
        return None
    context = email_context(request)
    context["console_url"] = f"{settings.CONSOLE_URL}{console_link(request)}"
    context["admin_url"] = (
        f"{settings.API_PUBLIC_URL}/{settings.ADMIN_URL}onboarding/onboardingrequest/"
        f"{request.pk}/change/"
    )
    return context


def demo_context(demo_pk: int) -> dict | None:
    demo = Demo.objects.select_related("request", "host").filter(pk=demo_pk).first()
    if demo is None or demo.status != Demo.Status.SCHEDULED:
        return None
    local = timezone.localtime(demo.starts_at)
    return {
        "demo": demo,
        "request": demo.request,
        "first_name": first_name(demo.request.contact_name),
        "when": f"{local:%A} {local.day} {local:%B} at {local:%H:%M}",
        "method": {"phone": "call", "online": "online demo", "visit": "school visit"}.get(
            demo.method, "demo"
        ),
        "host_name": demo.host.full_name,
    }


# --- jobs ------------------------------------------------------------------------------------


@shared_task(bind=True, max_retries=MAX_RETRIES)
def send_confirmation_sms(self, pk: int) -> None:
    request = _load(pk)
    if request is None:
        return
    try:
        outcome = send_sms(
            to=[request.contact_phone],
            message=confirmation_sms(request, product_name=settings.PRODUCT_NAME),
            purpose="onboarding.confirmation",
            idempotency_key=f"onboarding:{request.reference}:confirmation:sms",
        )
    except SendError as error:
        _retry_or_log(self, error, f"Confirmation SMS for {request.reference}")
        return
    if not outcome.already_sent:
        _system_event(
            request,
            "onboarding_request.confirmation_sent",
            f"Confirmation SMS sent to {mask_ghana_phone(request.contact_phone)}",
        )


@shared_task(bind=True, max_retries=MAX_RETRIES)
def send_confirmation_email(self, pk: int) -> None:
    request = _load(pk)
    if request is None:
        return
    support_email = settings.SUPPORT_EMAIL
    try:
        outcome = send_email(
            to=[request.contact_email],
            template="onboarding_confirmation",
            context=email_context(request),
            purpose="onboarding.confirmation",
            idempotency_key=f"onboarding:{request.reference}:confirmation:email",
            reply_to=[support_email] if support_email else None,
        )
    except SendError as error:
        _retry_or_log(self, error, f"Confirmation email for {request.reference}")
        return
    if not outcome.already_sent:
        _system_event(
            request,
            "onboarding_request.confirmation_sent",
            f"Confirmation email sent to {request.contact_email}",
        )


@shared_task
def notify_team(pk: int) -> None:
    """In-app (and per preferences, email/SMS) to everyone who handles onboarding, plus the
    shared inboxes in platform settings. Each delivery is its own retried job."""
    request = _load(pk)
    if request is None:
        return
    band = options.label(options.STUDENT_BANDS, request.student_band)
    plan = options.label(options.PLAN_CHOICES, request.plan)
    role = options.label(options.CONTACT_ROLES, request.contact_role)
    email = EmailSpec(
        template="onboarding_team_alert",
        context_builder="apps.onboarding.tasks.team_alert_context",
        builder_kwargs={"pk": request.pk},
        reply_to=[request.contact_email],
    )
    delivery = notify(
        events.NEW_ONBOARDING_REQUEST,
        recipients=[account.user for account in staff_with_permission(roles.ONBOARDING_MANAGE)],
        title=f"New onboarding request · {request.school_name}",
        body=f"{request.contact_name} ({role}) · {request.city} · {band} students · {plan}",
        link=console_link(request),
        action_label="View request",
        target=request,
        dedupe_key=request.reference,
        email=email,
        sms_text=f"{settings.PRODUCT_NAME}: new join request from {request.school_name} "
        f"({request.reference}).",
    )

    shared = [address for address in alert_emails() if address]
    if shared:
        send_email_task.delay(
            to=shared,
            template=email.template,
            context_builder=email.context_builder,
            builder_kwargs=email.builder_kwargs,
            purpose="onboarding.team_alert",
            idempotency_key=f"onboarding:{request.reference}:team_alert",
            reply_to=email.reply_to,
        )
    summary = delivery.describe()
    if shared:
        summary += f" · email to {', '.join(shared)}"
    if not delivery.people and not shared:
        logger.warning(
            "New join request %s, but no staff or alert emails are set up to hear about it.",
            request.reference,
        )
        summary = "No one to notify yet: add staff or alert emails in the console"
    _system_event(request, "onboarding_request.team_notified", summary)


def queue_demo_confirmation(demo_pk: int) -> None:
    """SMS and email to the school about a booked demo (each retried on its own)."""
    demo = Demo.objects.select_related("request", "host").filter(pk=demo_pk).first()
    if demo is None:
        return
    request = demo.request
    local = timezone.localtime(demo.starts_at)
    key = f"onboarding:{request.reference}:demo:{demo.public_id}"
    send_sms_task.delay(
        to=[request.contact_phone],
        message=demo_sms(
            product_name=settings.PRODUCT_NAME,
            school_name=request.school_name,
            method=demo.method,
            starts_at=local,
            host_name=demo.host.full_name,
        ),
        purpose="onboarding.demo_confirmation",
        idempotency_key=f"{key}:sms",
    )
    send_email_task.delay(
        to=[request.contact_email],
        template="demo_confirmation",
        context_builder="apps.onboarding.tasks.demo_context",
        builder_kwargs={"demo_pk": demo.pk},
        purpose="onboarding.demo_confirmation",
        idempotency_key=f"{key}:email",
        reply_to=[demo.host.email],
    )
    _system_event(
        request,
        "onboarding_request.confirmation_sent",
        f"Demo confirmation sent to the school by SMS and email ({local:%a} {local.day} "
        f"{local:%b}, {local:%H:%M})",
    )

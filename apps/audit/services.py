"""Record audit events: record_event("onboarding_request.created", target=obj, request=request)."""

import ipaddress
from typing import Any

from django.conf import settings
from django.db import models
from django.http import HttpRequest

from .models import AuditEvent


def client_ip(request: HttpRequest | None) -> str | None:
    """The visitor's IP address, honouring the proxy count set for rate limits."""
    if request is None:
        return None
    proxies = settings.REST_FRAMEWORK.get("NUM_PROXIES")
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR")
    candidate = request.META.get("REMOTE_ADDR")
    if forwarded and proxies:
        addresses = [part.strip() for part in forwarded.split(",") if part.strip()]
        if addresses:
            candidate = addresses[-min(proxies, len(addresses))]
    try:
        return str(ipaddress.ip_address(candidate)) if candidate else None
    except ValueError:
        return None


def user_agent(request: HttpRequest | None) -> str:
    if request is None:
        return ""
    return request.META.get("HTTP_USER_AGENT", "")[:300]


SYSTEM = "System"


def record_event(
    action: str,
    *,
    target: models.Model | None = None,
    actor=None,
    actor_label: str = "",
    summary: str = "",
    request: HttpRequest | None = None,
    metadata: dict[str, Any] | None = None,
    using: str | None = None,
) -> AuditEvent:
    if actor is None and request is not None:
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            actor = user
    event = AuditEvent(
        action=action,
        actor=actor,
        actor_label=actor_label,
        summary=summary[:300],
        ip_address=client_ip(request),
        user_agent=user_agent(request),
        metadata=metadata or {},
    )
    if target is not None:
        event.target_type = target._meta.label_lower
        event.target_id = str(target.pk)
        event.target_label = str(target)[:200]
    event.save(using=using)
    return event

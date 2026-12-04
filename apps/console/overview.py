"""Platform overview (screen 02): onboarding, schools, billing (Phase 14), activity, the job
queue and infrastructure."""

import logging

from django.conf import settings
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.audit.actions import describe
from apps.audit.models import AuditEvent
from apps.onboarding import stages
from apps.onboarding.models import OnboardingRequest
from apps.tenancy import statuses as school_statuses
from apps.tenancy.models import School

from . import roles
from .authentication import ConsoleViewMixin

logger = logging.getLogger(__name__)


def queued_jobs() -> int | None:
    """Jobs waiting in the Celery queue (None when there's no Redis, e.g. locally)."""
    if not settings.REDIS_URL:
        return None
    try:
        import redis

        client = redis.Redis.from_url(settings.REDIS_URL, socket_timeout=1)
        return int(client.llen("celery"))
    except Exception:
        logger.warning("Couldn't read the job queue length", exc_info=True)
        return None


def _school_counts() -> dict:
    from django.db.models import Count

    counts = dict(School.objects.values_list("status").annotate(n=Count("id")).order_by())
    live = sum(counts.get(s, 0) for s in school_statuses.SERVABLE)
    return {
        "total": live,
        "active": counts.get(school_statuses.ACTIVE, 0),
        "trial": counts.get(school_statuses.TRIAL, 0),
        "read_only": counts.get(school_statuses.READ_ONLY, 0),
        "suspended": counts.get(school_statuses.SUSPENDED, 0),
    }


def _last_backup_at():
    """When the last nightly backup finished (None before the first one)."""
    from apps.backups.models import Backup

    return (
        Backup.objects.filter(kind=Backup.Kind.SCHEDULED, status=Backup.Status.SUCCEEDED)
        .order_by("-finished_at")
        .values_list("finished_at", flat=True)
        .first()
    )


def billing_overview() -> dict:
    """Revenue this term, renewals in 30 days, upcoming renewals and the plan mix (02/02)."""
    from apps.billing.serializers import plain
    from apps.billing.services.reporting import overview

    return plain(overview())


class OverviewView(ConsoleViewMixin, APIView):
    permission_required = roles.OVERVIEW_VIEW

    @extend_schema(tags=["Console · overview"], summary="Platform overview")
    def get(self, request):
        events = []
        if self.staff.has_permission(roles.AUDIT_VIEW):  # activity can name people and emails
            events = AuditEvent.objects.select_related("actor").order_by("-occurred_at", "-id")[:8]
        return Response(
            {
                "today": timezone.localdate(),
                "onboarding": {
                    "new": OnboardingRequest.objects.filter(status=stages.NEW).count(),
                    "in_progress": OnboardingRequest.objects.filter(
                        status__in=stages.IN_PROGRESS
                    ).count(),
                    "approved": OnboardingRequest.objects.filter(status=stages.APPROVED).count(),
                },
                "recent_activity": [
                    {
                        "occurred_at": event.occurred_at,
                        "action": event.action,
                        # schools, payments, databases...: picks the icon in the console.
                        "category": describe(event.action).category,
                        "action_label": describe(event.action).label,
                        "title": event.target_label or describe(event.action).label,
                        "summary": event.summary,
                        "who": event.actor.full_name if event.actor else event.actor_label,
                    }
                    for event in events
                ],
                "jobs": {"queued": queued_jobs()},
                "schools": _school_counts(),
                "billing": billing_overview()
                if self.staff.has_permission(roles.BILLING_VIEW)
                else None,
                "infrastructure": {
                    "school_databases": School.objects.exclude(
                        database_status=school_statuses.DB_PENDING
                    ).count(),
                    "migration_failed": School.objects.filter(
                        database_status=school_statuses.DB_MIGRATION_FAILED
                    ).count(),
                    "backups": "Render point-in-time recovery",
                    "last_backup_at": _last_backup_at(),
                },
            }
        )

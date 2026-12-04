"""Platform audit log (screen 17)."""

from datetime import datetime, time, timedelta

from django.db.models import Q
from django.http import StreamingHttpResponse
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers
from rest_framework.generics import ListAPIView
from rest_framework.views import APIView

from apps.console import roles
from apps.console.authentication import ConsoleViewMixin
from apps.console.selectors import staff_member
from apps.core.csvexport import csv_rows
from apps.core.errors import ApiError
from apps.core.ipmask import mask_ip

from .actions import CATEGORIES, actions_in, describe
from .models import AuditEvent
from .services import record_event

TAGS = ["Console · audit log"]
EXPORT_LIMIT = 50_000


class AuditEventSerializer(serializers.ModelSerializer):
    who = serializers.SerializerMethodField()
    action_label = serializers.SerializerMethodField()
    category = serializers.SerializerMethodField()
    ip = serializers.SerializerMethodField()

    class Meta:
        model = AuditEvent
        fields = [
            "id",
            "occurred_at",
            "who",
            "action",
            "action_label",
            "category",
            "target_type",
            "target_label",
            "summary",
            "ip",
        ]

    def get_who(self, event) -> str:
        return event.actor.full_name if event.actor else (event.actor_label or "System")

    def get_action_label(self, event) -> str:
        return describe(event.action).label

    def get_category(self, event) -> str:
        return describe(event.action).category

    def get_ip(self, event) -> str:
        """Masked ('41.66.x.x') unless the viewer may see full addresses."""
        if self.context.get("full_ip"):
            return event.ip_address or ""
        return mask_ip(event.ip_address)


def _day(value: str | None):
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError as error:
        raise ApiError("Use YYYY-MM-DD for dates.", code="invalid_filter") from error


def _team_member(who: str):
    account = staff_member(who)
    return account.user if account else None


def filtered_events(params, *, person=_team_member, categories=CATEGORIES):
    """`person(who)` finds the signed-in user a "who" filter names (None: nobody); a
    school's log passes its own, and its own list of categories."""
    queryset = AuditEvent.objects.select_related("actor")
    who = params.get("who")
    if who == "system":
        queryset = queryset.filter(actor__isnull=True)
    elif who:
        user = person(who)
        queryset = queryset.filter(actor=user) if user else queryset.none()
    category = params.get("category")
    if category:
        if category not in categories:
            raise ApiError("Unknown category.", code="invalid_filter")
        queryset = queryset.filter(action__in=actions_in(category))
    search = (params.get("q") or "").strip()
    if search:
        queryset = queryset.filter(
            Q(summary__icontains=search)
            | Q(target_label__icontains=search)
            | Q(action__icontains=search)
            | Q(actor_label__icontains=search)
            | Q(actor__full_name__icontains=search)
        )
    since, until = _day(params.get("since")), _day(params.get("until"))
    if since:
        queryset = queryset.filter(
            occurred_at__gte=timezone.make_aware(datetime.combine(since, time.min))
        )
    if until:
        queryset = queryset.filter(
            occurred_at__lt=timezone.make_aware(datetime.combine(until, time.min))
            + timedelta(days=1)
        )
    return queryset.order_by("-occurred_at", "-id")


PARAMETERS = [
    OpenApiParameter("who", description='"system" or a team member\'s id'),
    OpenApiParameter("category", enum=list(CATEGORIES)),
    OpenApiParameter("q", description="Search details, target, action and names"),
    OpenApiParameter("since", description="YYYY-MM-DD"),
    OpenApiParameter("until", description="YYYY-MM-DD (inclusive)"),
]


class AuditLogView(ConsoleViewMixin, ListAPIView):
    permission_required = roles.AUDIT_VIEW
    serializer_class = AuditEventSerializer

    def get_queryset(self):
        return filtered_events(self.request.query_params)

    def get_serializer_context(self):
        return {
            **super().get_serializer_context(),
            "full_ip": self.staff.has_permission(roles.AUDIT_VIEW_IP),
        }

    @extend_schema(tags=TAGS, summary="Audit events, newest first", parameters=PARAMETERS)
    def get(self, request, *args, **kwargs):
        response = super().get(request, *args, **kwargs)
        response.data["categories"] = [{"key": k, "label": v} for k, v in CATEGORIES.items()]
        return response


class AuditExportView(ConsoleViewMixin, APIView):
    permission_required = roles.AUDIT_EXPORT

    @extend_schema(
        tags=TAGS,
        summary="Download the filtered audit log as CSV",
        parameters=PARAMETERS,
        responses={200: str},
    )
    def get(self, request):
        queryset = filtered_events(request.query_params)
        total = queryset.count()
        if total > EXPORT_LIMIT:
            raise ApiError(
                f"That's {total:,} events. Narrow the dates to {EXPORT_LIMIT:,} or fewer.",
                code="export_too_large",
            )
        full_ip = self.staff.has_permission(roles.AUDIT_VIEW_IP)
        record_event(
            "audit_log.exported",
            actor=self.staff.user,
            summary=f"Exported {total} audit event{'s' if total != 1 else ''} as CSV",
            metadata={"filters": dict(request.query_params.lists())},
            request=request,
        )
        header = ["When", "Who", "Action", "Target", "Details", "IP"]
        rows = (
            [
                timezone.localtime(e.occurred_at).strftime("%Y-%m-%d %H:%M:%S"),
                e.actor.full_name if e.actor else (e.actor_label or "System"),
                describe(e.action).label,
                e.target_label,
                e.summary,
                (e.ip_address or "") if full_ip else mask_ip(e.ip_address),
            ]
            for e in queryset.iterator(chunk_size=1000)
        )
        stamp = timezone.localtime().strftime("%Y-%m-%d")
        response = StreamingHttpResponse(
            csv_rows(header, rows), content_type="text/csv; charset=utf-8"
        )
        response["Content-Disposition"] = f'attachment; filename="audit-log-{stamp}.csv"'
        return response

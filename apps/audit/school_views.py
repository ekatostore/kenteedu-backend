"""A school's own audit log (Settings → Audit log, 09/05). Its events live in the school's
database; addresses are always masked ('102.176.x.x'). Rows are kept for
AUDIT_RETENTION_YEARS (apps.backups.audit_retention)."""

import uuid

from django.conf import settings
from django.http import HttpResponse
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.generics import ListAPIView
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access.authentication import SchoolViewMixin
from apps.core.csvexport import csv_rows
from apps.core.errors import ApiError
from apps.core.ipmask import mask_ip

from .actions import SCHOOL_CATEGORIES, describe
from .console_views import EXPORT_LIMIT, PARAMETERS, filtered_events
from .models import AuditEvent
from .services import record_event

TAGS = ["School · audit log"]
VIEW, EXPORT = ("audit_log", "view"), ("audit_log", "export")


def _person(who: str):
    """A "who" filter names a SchoolAccount (its public id)."""
    from apps.access.models import SchoolAccount

    try:
        public_id = uuid.UUID(str(who))
    except ValueError:
        return None
    account = SchoolAccount.all_objects.select_related("user").filter(public_id=public_id).first()
    return account.user if account else None


def school_events(params):
    return filtered_events(params, person=_person, categories=SCHOOL_CATEGORIES).select_related(
        "actor__school_account__role"
    )


def _who(event) -> str:
    return event.actor.full_name if event.actor else (event.actor_label or "System")


def _role(event) -> str:
    account = getattr(event.actor, "school_account", None) if event.actor else None
    return account.role.name if account and account.role_id else ""


class SchoolAuditEventSerializer(serializers.ModelSerializer):
    who = serializers.SerializerMethodField()
    role = serializers.SerializerMethodField()
    action_label = serializers.SerializerMethodField()
    category = serializers.SerializerMethodField()
    ip = serializers.SerializerMethodField()

    class Meta:
        model = AuditEvent
        fields = [
            "id",
            "occurred_at",
            "who",
            "role",
            "action",
            "action_label",
            "category",
            "target_type",
            "target_label",
            "summary",
            "ip",
        ]

    def get_who(self, event) -> str:
        return _who(event)

    def get_role(self, event) -> str:
        return _role(event)

    def get_action_label(self, event) -> str:
        return describe(event.action).label

    def get_category(self, event) -> str:
        return describe(event.action).category

    def get_ip(self, event) -> str:
        return mask_ip(event.ip_address)


class SchoolAuditLogView(SchoolViewMixin, ListAPIView):
    permission_required = VIEW
    serializer_class = SchoolAuditEventSerializer

    def get_queryset(self):
        return school_events(self.request.query_params)

    @extend_schema(
        tags=TAGS,
        summary="Audit events, newest first",
        parameters=PARAMETERS,
        description='"who" is a user\'s id (Settings → Users) or "system".',
    )
    def get(self, request, *args, **kwargs):
        response = super().get(request, *args, **kwargs)
        response.data["categories"] = [{"key": k, "label": v} for k, v in SCHOOL_CATEGORIES.items()]
        response.data["kept_for_years"] = settings.AUDIT_RETENTION_YEARS
        return response


class SchoolAuditPeopleView(SchoolViewMixin, APIView):
    """The "User" filter: everyone who appears in the log, by name."""

    permission_required = VIEW

    @extend_schema(tags=TAGS, summary="People who appear in the audit log")
    def get(self, request):
        from apps.access.models import SchoolAccount

        actors = AuditEvent.objects.filter(actor__isnull=False).values("actor_id")
        accounts = (
            SchoolAccount.all_objects.select_related("user", "role")
            .filter(user_id__in=actors)
            .order_by("user__full_name")
        )
        return Response(
            {
                "results": [
                    {
                        "id": str(a.public_id),
                        "name": a.user.full_name or a.user.email or a.user.phone or "",
                        "role": a.role.name if a.role_id else "",
                    }
                    for a in accounts
                ]
            }
        )


class SchoolAuditExportView(SchoolViewMixin, APIView):
    permission_required = EXPORT

    @extend_schema(
        tags=TAGS,
        summary="Download the filtered audit log as CSV",
        parameters=PARAMETERS,
        responses={200: str},
    )
    def get(self, request):
        queryset = school_events(request.query_params)
        total = queryset.count()
        if total > EXPORT_LIMIT:
            raise ApiError(
                f"That's {total:,} events. Narrow the dates to {EXPORT_LIMIT:,} or fewer.",
                code="export_too_large",
            )
        record_event(
            "audit_log.exported",
            actor=request.user,
            summary=f"Exported {total} audit event{'s' if total != 1 else ''} as CSV",
            metadata={"filters": dict(request.query_params.lists())},
            request=request._request,
        )
        header = ["When", "User", "Role", "Action", "Record", "Details", "IP address"]
        rows = (
            [
                timezone.localtime(e.occurred_at).strftime("%Y-%m-%d %H:%M:%S"),
                _who(e),
                _role(e),
                describe(e.action).label,
                e.target_label,
                e.summary,
                mask_ip(e.ip_address),
            ]
            for e in queryset.iterator(chunk_size=1000)
        )
        stamp = timezone.localtime().strftime("%Y-%m-%d")
        # Built while the school's database is in use (a streamed body would be read after).
        response = HttpResponse(
            "".join(csv_rows(header, rows)), content_type="text/csv; charset=utf-8"
        )
        response["Content-Disposition"] = f'attachment; filename="audit-log-{stamp}.csv"'
        return response

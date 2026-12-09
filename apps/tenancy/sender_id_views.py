from django.db.models import Count, Q
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.console import roles
from apps.console.authentication import ConsoleViewMixin
from apps.core.errors import NotFoundError

from . import sender_ids
from .models import SenderId

TAGS = ["Console · SMS sender IDs"]
LIST_LIMIT = 200
FILTERS = {
    "pending": Q(status=SenderId.Status.PENDING),
    "approved": Q(status=SenderId.Status.APPROVED, paused_at__isnull=True),
    "paused": Q(status=SenderId.Status.APPROVED, paused_at__isnull=False),
    "rejected": Q(status=SenderId.Status.REJECTED),
    "all": Q(),
}


def _row(found: SenderId) -> dict:
    decided_by = found.decided_by.full_name if found.decided_by_id else ""
    return {
        "id": str(found.public_id),
        "school": {
            "id": str(found.school.public_id),
            "name": found.school.name,
            "slug": found.school.slug,
        },
        "name": found.name,
        "purpose": found.purpose,
        "status": found.status,
        "status_label": found.get_status_display(),
        "asked_by": found.requested_by_name,
        "asked_by_email": found.requested_by_email,
        "asked_at": found.created_at,
        "decided_at": found.decided_at,
        "decided_by": decided_by,
        "note": found.decision_note,
        "paused": found.paused_at is not None,
        "paused_at": found.paused_at,
        "pause_reason": found.pause_reason,
    }


def _found(sender_id) -> SenderId:
    found = (
        SenderId.objects.select_related("school", "decided_by").filter(public_id=sender_id).first()
    )
    if found is None:
        raise NotFoundError("That sender ID request doesn’t exist.")
    return found


def _counts() -> dict:
    return SenderId.objects.aggregate(
        **{name: Count("id", filter=q) for name, q in FILTERS.items() if name != "all"}
    )


class SenderIdSummaryView(ConsoleViewMixin, APIView):
    permission_required = roles.SCHOOLS_VIEW

    @extend_schema(tags=TAGS, summary="How many sender IDs need the team")
    def get(self, request):
        return Response({"counts": _counts()})


class SenderIdListView(ConsoleViewMixin, APIView):
    permission_required = roles.SCHOOLS_VIEW

    @extend_schema(
        tags=TAGS,
        summary="Schools' SMS sender IDs",
        parameters=[OpenApiParameter("status", enum=list(FILTERS)), OpenApiParameter("q")],
    )
    def get(self, request):
        chosen = request.query_params.get("status") or "pending"
        rows = SenderId.objects.select_related("school", "decided_by").filter(
            FILTERS.get(chosen, FILTERS["pending"])
        )
        search = (request.query_params.get("q") or "").strip()
        if search:
            rows = rows.filter(
                Q(name__icontains=search)
                | Q(school__name__icontains=search)
                | Q(school__slug__icontains=search)
            )
        rows = rows.order_by("created_at" if chosen == "pending" else "-created_at")
        return Response(
            {
                "results": [_row(r) for r in rows[:LIST_LIMIT]],
                "counts": _counts(),
                "platform_sender": sender_ids.platform_sender(),
            }
        )


class RejectSerializer(serializers.Serializer):
    note = serializers.CharField(max_length=300)


class SenderIdApproveView(ConsoleViewMixin, APIView):
    permission_required = roles.SCHOOLS_MANAGE

    @extend_schema(
        tags=TAGS,
        summary="Approve a sender ID (it's registered and approved on Arkesel)",
        request=None,
    )
    def post(self, request, sender_id):
        found = sender_ids.approve(_found(sender_id), by=request.user, request=request)
        return Response(_row(found))


class SenderIdRejectView(ConsoleViewMixin, APIView):
    permission_required = roles.SCHOOLS_MANAGE

    @extend_schema(
        tags=TAGS,
        summary="Don't approve a sender ID (the school sees why)",
        request=RejectSerializer,
    )
    def post(self, request, sender_id):
        data = RejectSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        found = sender_ids.reject(
            _found(sender_id), by=request.user, note=data.validated_data["note"], request=request
        )
        return Response(_row(found))


class SenderIdResumeView(ConsoleViewMixin, APIView):
    permission_required = roles.SCHOOLS_MANAGE

    @extend_schema(tags=TAGS, summary="Use a paused sender ID again", request=None)
    def post(self, request, sender_id):
        found = sender_ids.resume(_found(sender_id), by=request.user, request=request)
        return Response(_row(found))

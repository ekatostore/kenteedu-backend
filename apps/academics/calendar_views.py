"""The school calendar: everyone sees what's for them; staff who post announcements manage
events."""

from datetime import date

from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers, status
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access.authentication import SchoolViewMixin
from apps.core.errors import NotFoundError

from .models import CalendarEvent
from .services import calendar

TAG = ["School · calendar"]


class EventInput(serializers.Serializer):
    title = serializers.CharField(max_length=120)
    starts_on = serializers.DateField()
    ends_on = serializers.DateField(required=False, allow_null=True)
    starts_at = serializers.TimeField(required=False, allow_null=True)
    location = serializers.CharField(max_length=80, required=False, allow_blank=True)
    audience = serializers.ChoiceField(CalendarEvent.Audience.values, default="everyone")
    note = serializers.CharField(max_length=300, required=False, allow_blank=True)


def event_data(event: CalendarEvent) -> dict:
    return {
        "id": str(event.public_id),
        "title": event.title,
        "starts_on": event.starts_on,
        "ends_on": event.ends_on,
        "starts_at": event.starts_at,
        "location": event.location,
        "audience": event.audience,
        "audience_label": event.get_audience_display(),
        "note": event.note,
    }


def _whole_school(view) -> None:
    """Teachers may post announcements to their own classes, but the school calendar is the
    whole school's: only staff who see the whole school manage it."""
    if view.account.role.data_scope != "all":
        raise PermissionDenied("Only staff who see the whole school can change the calendar.")


class CalendarView(SchoolViewMixin, APIView):
    permission_required = {"GET": None, "POST": ("announcements", "create")}

    @extend_schema(
        tags=TAG,
        summary="Coming up: events, term dates and exams",
        parameters=[
            OpenApiParameter("from", description="YYYY-MM-DD (today)"),
            OpenApiParameter("days", description="How far ahead (60)"),
        ],
    )
    def get(self, request):
        start = request.query_params.get("from")
        days = min(int(request.query_params.get("days") or 60), 366)
        items = calendar.coming_up(
            self.account, today=date.fromisoformat(start) if start else None, days=days
        )
        return Response({"results": items})

    @extend_schema(tags=TAG, summary="Add an event", request=EventInput)
    def post(self, request):
        _whole_school(self)
        data = EventInput(data=request.data)
        data.is_valid(raise_exception=True)
        event = calendar.save(dict(data.validated_data), by=request.user, request=request._request)
        return Response(event_data(event), status=status.HTTP_201_CREATED)


def _event(event_id) -> CalendarEvent:
    found = CalendarEvent.objects.filter(public_id=event_id).first()
    if found is None:
        raise NotFoundError("That event doesn’t exist.")
    return found


class EventDetailView(SchoolViewMixin, APIView):
    permission_required = {
        "PATCH": ("announcements", "edit"),
        "DELETE": ("announcements", "delete"),
    }

    @extend_schema(tags=TAG, summary="Change an event", request=EventInput)
    def patch(self, request, event_id):
        _whole_school(self)
        data = EventInput(data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        event = calendar.save(
            dict(data.validated_data),
            event=_event(event_id),
            by=request.user,
            request=request._request,
        )
        return Response(event_data(event))

    @extend_schema(tags=TAG, summary="Remove an event")
    def delete(self, request, event_id):
        _whole_school(self)
        _event(event_id).delete(by=request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)

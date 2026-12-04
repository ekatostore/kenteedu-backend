"""Console notification centre (screen 13)."""

from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.generics import ListAPIView
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.console import roles
from apps.console.authentication import ConsoleViewMixin
from apps.console.selectors import staff_with_permission
from apps.console.serializers import staff_ref
from apps.console.services.platform_settings import alert_emails
from apps.core.errors import NotFoundError

from . import services
from .events import CATEGORIES, EVENTS, NEW_ONBOARDING_REQUEST, Channels
from .models import Notification
from .serializers import NotificationSerializer, PreferencesUpdateSerializer

TAGS = ["Console · notifications"]


class NotificationListView(ConsoleViewMixin, ListAPIView):
    serializer_class = NotificationSerializer

    def get_queryset(self):
        queryset = Notification.objects.filter(recipient=self.request.user)
        if self.request.query_params.get("filter") == "unread":
            queryset = queryset.filter(read_at__isnull=True)
        category = self.request.query_params.get("category")
        if category in CATEGORIES:
            queryset = queryset.filter(category=category)
        return queryset.order_by("-created_at")

    @extend_schema(
        tags=TAGS,
        summary="My notifications (newest first)",
        parameters=[
            OpenApiParameter("filter", enum=["all", "unread"]),
            OpenApiParameter("category", enum=list(CATEGORIES)),
        ],
    )
    def get(self, request, *args, **kwargs):
        response = super().get(request, *args, **kwargs)
        mine = Notification.objects.filter(recipient=request.user, read_at__isnull=True)
        response.data["unread_count"] = mine.count()
        response.data["unread_by_category"] = {
            category: mine.filter(category=category).count() for category in CATEGORIES
        }
        return response


class NotificationReadView(ConsoleViewMixin, APIView):
    @extend_schema(
        tags=TAGS, summary="Mark one as read", request=None, responses=NotificationSerializer
    )
    def post(self, request, notification_id):
        notification = Notification.objects.filter(
            recipient=request.user, public_id=notification_id
        ).first()
        if notification is None:
            raise NotFoundError("That notification doesn’t exist.")
        if notification.read_at is None:
            notification.read_at = timezone.now()
            notification.save(update_fields=["read_at", "updated_at"])
        return Response(NotificationSerializer(notification).data)


class NotificationReadAllView(ConsoleViewMixin, APIView):
    @extend_schema(tags=TAGS, summary="Mark all as read", request=None)
    def post(self, request):
        now = timezone.now()
        updated = Notification.objects.filter(recipient=request.user, read_at__isnull=True).update(
            read_at=now, updated_at=now
        )
        return Response({"marked_read": updated})


def _preferences(user) -> list[dict]:
    return [
        {"event": event, "label": info.label, **vars(services.channels_for(user, event))}
        for event, info in EVENTS.items()
    ]


class PreferencesView(ConsoleViewMixin, APIView):
    @extend_schema(tags=TAGS, summary="How I'm notified, and who gets onboarding requests")
    def get(self, request):
        return Response(self._body(request))

    @extend_schema(
        tags=TAGS, summary="Change how I'm notified", request=PreferencesUpdateSerializer
    )
    def put(self, request):
        data = PreferencesUpdateSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        services.set_preferences(
            request.user,
            {
                item["event"]: Channels(item["in_app"], item["email"], item["sms"])
                for item in data.validated_data["preferences"]
            },
        )
        return Response(self._body(request), status=status.HTTP_200_OK)

    def _body(self, request) -> dict:
        audience = staff_with_permission(EVENTS[NEW_ONBOARDING_REQUEST].audience_permission)
        return {
            "preferences": _preferences(request.user),
            "onboarding_audience": {
                "rule": "Everyone whose role handles onboarding (Super Admin, Developer, Support)",
                "people": [
                    {
                        **staff_ref(account.user),
                        "role_label": account.role_label,
                        "notified": services.channels_for(
                            account.user, NEW_ONBOARDING_REQUEST
                        ).in_app,
                    }
                    for account in audience
                ],
                "also_email": alert_emails(),
                "can_edit_also_email": self.staff.has_permission(roles.SETTINGS_MANAGE),
            },
        }

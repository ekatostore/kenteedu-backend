from rest_framework import serializers

from .events import EVENTS
from .models import Notification


class NotificationSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="public_id")
    category_label = serializers.CharField(source="get_category_display")
    is_read = serializers.SerializerMethodField()

    class Meta:
        model = Notification
        fields = [
            "id",
            "event",
            "category",
            "category_label",
            "title",
            "body",
            "link",
            "action_label",
            "created_at",
            "read_at",
            "is_read",
        ]

    def get_is_read(self, notification: Notification) -> bool:
        return notification.read_at is not None


class PreferenceSerializer(serializers.Serializer):
    event = serializers.ChoiceField(list(EVENTS))
    label = serializers.CharField(read_only=True)
    in_app = serializers.BooleanField()
    email = serializers.BooleanField()
    sms = serializers.BooleanField()


class PreferencesUpdateSerializer(serializers.Serializer):
    preferences = PreferenceSerializer(many=True)

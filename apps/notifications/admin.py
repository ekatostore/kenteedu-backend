from django.contrib import admin

from .models import Notification


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ["created_at", "recipient", "title", "category", "read_at"]
    list_filter = ["category", "event"]
    search_fields = ["title", "recipient__email"]

    def has_add_permission(self, request):
        return False

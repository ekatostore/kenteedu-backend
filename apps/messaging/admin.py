from django.contrib import admin

from .models import MessageLog


@admin.register(MessageLog)
class MessageLogAdmin(admin.ModelAdmin):
    list_display = ["created_at", "channel", "purpose", "recipient_list", "status", "attempts"]
    list_filter = ["channel", "status", "purpose"]
    search_fields = ["idempotency_key", "subject", "body", "recipients"]
    date_hierarchy = "created_at"
    readonly_fields = [field.name for field in MessageLog._meta.fields]

    @admin.display(description="To")
    def recipient_list(self, log: MessageLog) -> str:
        return ", ".join(log.recipients)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

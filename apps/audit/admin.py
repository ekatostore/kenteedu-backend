from django.contrib import admin

from .models import AuditEvent


@admin.register(AuditEvent)
class AuditEventAdmin(admin.ModelAdmin):
    list_display = ["occurred_at", "who", "action", "target_label", "ip_address"]
    list_filter = ["action"]
    search_fields = ["action", "target_label", "target_id", "actor_label", "actor__email"]
    date_hierarchy = "occurred_at"
    readonly_fields = [field.name for field in AuditEvent._meta.fields]

    @admin.display(description="Who")
    def who(self, event: AuditEvent) -> str:
        return str(event.actor or event.actor_label or "System")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

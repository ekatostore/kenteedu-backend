from django.contrib import admin

from .models import ContactMessage


@admin.register(ContactMessage)
class ContactMessageAdmin(admin.ModelAdmin):
    list_display = [
        "reference",
        "full_name",
        "topic",
        "reply_to",
        "school_name",
        "status",
        "created_at",
    ]
    list_filter = ["status", "topic", "reply_channel"]
    search_fields = ["reference", "full_name", "reply_to", "school_name", "message"]
    date_hierarchy = "created_at"
    list_editable = ["status"]
    readonly_fields = [
        "reference",
        "public_id",
        "ip_address",
        "user_agent",
        "created_at",
        "updated_at",
    ]

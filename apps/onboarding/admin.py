"""Until the platform console exists (Phase 2), the team reads join requests here."""

from django.contrib import admin

from .models import Demo, OnboardingNote, OnboardingRequest


class NoteInline(admin.TabularInline):
    model = OnboardingNote
    extra = 0
    fields = ["body", "author", "created_at"]
    readonly_fields = ["author", "created_at"]


class DemoInline(admin.TabularInline):
    model = Demo
    fk_name = "request"
    extra = 0
    fields = ["method", "starts_at", "duration_minutes", "host", "status"]
    readonly_fields = fields
    can_delete = False


@admin.register(OnboardingRequest)
class OnboardingRequestAdmin(admin.ModelAdmin):
    inlines = [NoteInline, DemoInline]
    list_display = [
        "reference",
        "school_name",
        "region",
        "student_band",
        "contact_name",
        "contact_phone",
        "plan",
        "contact_method",
        "preferred_date",
        "status",
        "created_at",
    ]
    list_filter = ["status", "region", "plan", "contact_method", "school_type"]
    search_fields = ["reference", "school_name", "contact_name", "contact_email", "contact_phone"]
    date_hierarchy = "created_at"
    list_editable = ["status"]
    readonly_fields = [
        "reference",
        "public_id",
        "consent_at",
        "ip_address",
        "user_agent",
        "created_at",
        "updated_at",
    ]
    fieldsets = (
        (None, {"fields": ("reference", "status", "owner", "decline_reason")}),
        (
            "School",
            {
                "fields": (
                    "school_name",
                    "school_type",
                    "region",
                    "city",
                    "student_band",
                    "campuses",
                    "website",
                )
            },
        ),
        (
            "Contact person",
            {
                "fields": (
                    "contact_name",
                    "contact_role",
                    "contact_phone",
                    "contact_email",
                    "whatsapp_ok",
                )
            },
        ),
        (
            "What they need",
            {"fields": ("plan", "optional_modules", "current_system", "start_term")},
        ),
        (
            "Call or demo",
            {"fields": ("contact_method", "preferred_date", "preferred_time", "notes")},
        ),
        (
            "Record",
            {
                "classes": ("collapse",),
                "fields": (
                    "public_id",
                    "consent_at",
                    "ip_address",
                    "user_agent",
                    "created_at",
                    "updated_at",
                ),
            },
        ),
    )

from django.contrib import admin

from .models import PlatformSettings, StaffAccount, StaffSetupLink


@admin.register(StaffAccount)
class StaffAccountAdmin(admin.ModelAdmin):
    """Read-mostly: manage the team from the console, where every change is audited."""

    list_display = ["user", "role", "is_active", "two_step", "last_seen_at", "locked_until"]
    list_filter = ["role", "is_active"]
    search_fields = ["user__full_name", "user__email"]
    exclude = ["totp_secret", "totp_last_step"]
    readonly_fields = [
        "user",
        "role",
        "is_active",
        "totp_confirmed_at",
        "failed_sign_ins",
        "locked_until",
        "credentials_version",
        "last_seen_at",
        "requests_seen_at",
        "invited_by",
        "public_id",
    ]

    @admin.display(boolean=True, description="2-step")
    def two_step(self, account):
        return account.two_step_enabled

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(StaffSetupLink)
class StaffSetupLinkAdmin(admin.ModelAdmin):
    list_display = ["email", "purpose", "role", "created_at", "expires_at", "used_at", "revoked_at"]
    list_filter = ["purpose"]
    exclude = ["token_hash", "pending_totp_secret"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(PlatformSettings)
class PlatformSettingsAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

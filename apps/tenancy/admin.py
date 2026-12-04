from django.contrib import admin

from .models import DatabaseServer, MigrationRollout, Plan, ProvisioningRun, School, Subscription


@admin.register(DatabaseServer)
class DatabaseServerAdmin(admin.ModelAdmin):
    list_display = ["name", "label", "region", "url_env", "accepting_new_schools"]


@admin.register(Plan)
class PlanAdmin(admin.ModelAdmin):
    list_display = ["label", "code", "price_per_student", "per", "grace_days"]


class SubscriptionInline(admin.StackedInline):
    model = Subscription
    extra = 0


@admin.register(School)
class SchoolAdmin(admin.ModelAdmin):
    """Read-mostly: create and change schools in the console, where it's audited."""

    list_display = ["name", "slug", "status", "database_status", "schema_version", "created_at"]
    list_filter = ["status", "database_status", "database_server"]
    search_fields = ["name", "slug", "admin_email"]
    inlines = [SubscriptionInline]
    readonly_fields = [
        "tenant_number",
        "slug",
        "database_name",
        "database_server",
        "database_status",
        "schema_version",
        "schema_fingerprint",
        "migrated_at",
        "status",
        "went_live_at",
        "public_id",
        "created_by",
    ]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ProvisioningRun)
class ProvisioningRunAdmin(admin.ModelAdmin):
    list_display = ["school", "status", "started_at", "finished_at"]
    readonly_fields = [f.name for f in ProvisioningRun._meta.fields]

    def has_add_permission(self, request):
        return False


@admin.register(MigrationRollout)
class MigrationRolloutAdmin(admin.ModelAdmin):
    list_display = ["release", "status", "created_at", "finished_at", "started_by_label"]

    def has_add_permission(self, request):
        return False

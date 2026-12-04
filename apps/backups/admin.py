from django.contrib import admin

from .models import Backup, Restore


class ReadOnly(admin.ModelAdmin):
    """Records of what happened: changed only by the backup jobs."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Backup)
class BackupAdmin(ReadOnly):
    list_display = ("database_name", "kind", "status", "started_at", "size_bytes", "verified_at")
    list_filter = ("kind", "status")
    search_fields = ("database_name", "key")


@admin.register(Restore)
class RestoreAdmin(ReadOnly):
    list_display = ("school", "kind", "status", "started_at", "to_database", "undo_until")
    list_filter = ("kind", "status")

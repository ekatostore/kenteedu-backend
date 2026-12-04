from django.urls import path

from . import console_views as v

urlpatterns = [
    path("backups/", v.BackupListView.as_view(), name="backups"),
    path("backups/status/", v.StatusView.as_view(), name="backups-status"),
    path("backups/<uuid:backup_id>/", v.BackupDetailView.as_view(), name="backup"),
    path("backups/<uuid:backup_id>/restore/", v.RestoreView.as_view(), name="backup-restore"),
    path("restores/", v.RestoreListView.as_view(), name="restores"),
    path("restores/<uuid:restore_id>/", v.RestoreDetailView.as_view(), name="restore"),
    path("restores/<uuid:restore_id>/undo/", v.UndoView.as_view(), name="restore-undo"),
    path("schools/<uuid:school_id>/archive/", v.ArchiveView.as_view(), name="school-archive"),
    path("schools/<uuid:school_id>/unarchive/", v.UnarchiveView.as_view(), name="school-unarchive"),
    path("schools/<uuid:school_id>/purge/", v.PurgeView.as_view(), name="school-purge"),
]

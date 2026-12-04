"""Console API for backups (screen 09 "Backup all", "Last backup"; school detail backups),
restores, archiving and purging. Restoring, undoing, archiving and purging are for Platform
Super Admins, who type the school's subdomain to confirm."""

from django.db import transaction
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers, status
from rest_framework.exceptions import PermissionDenied
from rest_framework.generics import ListAPIView
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.audit.services import record_event
from apps.console import roles
from apps.console.authentication import ConsoleViewMixin
from apps.core.errors import ApiError, Conflict, NotFoundError
from apps.tenancy import statuses
from apps.tenancy.models import School

from . import jobs, storage
from .models import Backup, Restore

TAG = ["Console · backups"]


def _super_admin(view) -> None:
    if view.staff.role != roles.SUPER_ADMIN:
        raise PermissionDenied("Only a Platform Super Admin can do this.", code="permission_denied")


def _school(public_id) -> School:
    found = School.objects.select_related("database_server").filter(public_id=public_id).first()
    if found is None:
        raise NotFoundError("That school doesn’t exist.")
    return found


def _confirm(school: School, typed: str) -> None:
    if (typed or "").strip().lower() != school.slug:
        raise ApiError(
            "Type the school's subdomain exactly to confirm.", code="confirmation_mismatch"
        )


def _ready() -> None:
    try:
        storage.get_storage()
    except storage.NotConfigured as error:
        raise ApiError(str(error), code="backups_not_configured") from error


def _who(user) -> str:
    return user.get_full_name() if user else "System"


def backup_data(b: Backup) -> dict:
    return {
        "id": str(b.public_id),
        "school": (
            {"id": str(b.school.public_id), "name": b.school.name, "slug": b.school.slug}
            if b.school_id
            else None
        ),
        "database": b.database_name,
        "kind": b.kind,
        "kind_label": b.get_kind_display(),
        "status": b.status,
        "status_label": b.get_status_display(),
        "started_at": b.started_at,
        "finished_at": b.finished_at,
        "size_bytes": b.size_bytes,
        "database_size_bytes": b.database_size_bytes,
        "tables": b.tables,
        "rows": b.rows,
        "release": b.release,
        "verified_at": b.verified_at,
        "error": b.error,
        "requested_by": _who(b.requested_by) if b.requested_by_id else "Nightly",
    }


def restore_data(r: Restore, *, log: bool = False) -> dict:
    data = {
        "id": str(r.public_id),
        "kind": r.kind,
        "kind_label": r.get_kind_display(),
        "status": r.status,
        "status_label": r.get_status_display(),
        "school": ({"id": str(r.school.public_id), "name": r.school.name} if r.school_id else None),
        "backup": {"id": str(r.backup.public_id), "started_at": r.backup.started_at},
        "from_database": r.from_database,
        "to_database": r.to_database,
        "started_at": r.started_at,
        "finished_at": r.finished_at,
        "undo_until": r.undo_until,
        "can_undo": bool(
            r.kind == Restore.Kind.RESTORE
            and r.status == Restore.Status.SUCCEEDED
            and r.undo_until
            and not r.cleaned_at
        ),
        "error": r.error,
        "requested_by": _who(r.requested_by),
    }
    if log:
        data["log"] = r.log
    return data


class ConfirmSerializer(serializers.Serializer):
    confirm_slug = serializers.CharField()


class RestoreInputSerializer(ConfirmSerializer):
    safety_backup = serializers.BooleanField(default=True)


class BackupNowSerializer(serializers.Serializer):
    school = serializers.UUIDField(required=False, allow_null=True)
    platform = serializers.BooleanField(default=False)
    all = serializers.BooleanField(default=False)

    def validate(self, attrs):
        chosen = [bool(attrs.get("school")), attrs["platform"], attrs["all"]]
        if sum(chosen) != 1:
            raise serializers.ValidationError("Choose a school, the platform, or all.")
        return attrs


class StatusView(ConsoleViewMixin, APIView):
    permission_required = roles.DATABASES_MANAGE

    @extend_schema(tags=TAG, summary="Backups: set-up, last night, last drill")
    def get(self, request):
        last_nightly = (
            Backup.objects.filter(kind=Backup.Kind.SCHEDULED).order_by("-started_at").first()
        )
        night = []
        if last_nightly:
            since = last_nightly.started_at.replace(hour=0, minute=0, second=0, microsecond=0)
            night = list(
                Backup.objects.filter(
                    kind=Backup.Kind.SCHEDULED, started_at__gte=since
                ).values_list("status", flat=True)
            )
        drill = Restore.objects.filter(kind=Restore.Kind.DRILL).order_by("-started_at").first()
        return Response(
            {
                "configured": storage.configured(),
                "storage": storage.describe(),
                "last_night": {
                    "started_at": last_nightly.started_at if last_nightly else None,
                    "succeeded": night.count(Backup.Status.SUCCEEDED),
                    "failed": night.count(Backup.Status.FAILED),
                    "running": night.count(Backup.Status.RUNNING),
                },
                "last_drill": restore_data(drill) if drill else None,
            }
        )


class BackupListView(ConsoleViewMixin, ListAPIView):
    permission_required = {"GET": roles.DATABASES_MANAGE, "POST": roles.DATABASES_MANAGE}

    def get_queryset(self):
        found = Backup.objects.select_related("school", "requested_by")
        params = self.request.query_params
        if params.get("school") == "platform":
            found = found.filter(school__isnull=True)
        elif params.get("school"):
            found = found.filter(school__public_id=params["school"])
        if params.get("status"):
            found = found.filter(status=params["status"])
        if params.get("kind"):
            found = found.filter(kind=params["kind"])
        return found

    @extend_schema(
        tags=TAG,
        summary="Backups",
        parameters=[
            OpenApiParameter("school", description="School id, or 'platform'"),
            OpenApiParameter("status", enum=Backup.Status.values),
            OpenApiParameter("kind", enum=Backup.Kind.values),
        ],
    )
    def get(self, request, *args, **kwargs):
        page = self.paginate_queryset(self.get_queryset())
        return self.get_paginated_response([backup_data(b) for b in page])

    @extend_schema(
        tags=TAG,
        summary="Back up now (one school, the platform, or everything)",
        request=BackupNowSerializer,
    )
    def post(self, request):
        from .tasks import backup_database, run_backup

        _ready()
        data = BackupNowSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        values = data.validated_data
        user = self.staff.user
        if values["all"]:
            targets = [None, *jobs.schools_to_back_up().values_list("pk", flat=True)]
            transaction.on_commit(
                lambda: [backup_database.delay(pk, Backup.Kind.MANUAL, user.pk) for pk in targets]
            )
            record_event(
                "backups.backup_all",
                actor=user,
                request=request,
                summary=f"{len(targets)} databases",
            )
            return Response({"queued": len(targets)}, status=status.HTTP_202_ACCEPTED)
        school = _school(values["school"]) if values.get("school") else None
        backup = jobs.start_backup(school=school, kind=Backup.Kind.MANUAL, by=user)
        transaction.on_commit(lambda: run_backup.delay(backup.pk))
        record_event(
            "backups.backup_started",
            actor=user,
            target=school,
            request=request,
            summary=backup.database_name,
        )
        return Response(backup_data(backup), status=status.HTTP_202_ACCEPTED)


def _backup(backup_id) -> Backup:
    found = (
        Backup.objects.select_related("school__database_server", "requested_by")
        .filter(public_id=backup_id)
        .first()
    )
    if found is None:
        raise NotFoundError("That backup doesn’t exist.")
    return found


class BackupDetailView(ConsoleViewMixin, APIView):
    permission_required = roles.DATABASES_MANAGE

    @extend_schema(tags=TAG, summary="Backup")
    def get(self, request, backup_id):
        backup = _backup(backup_id)
        return Response({**backup_data(backup), "tables_detail": backup.summary.get("tables", {})})


class RestoreView(ConsoleViewMixin, APIView):
    permission_required = roles.DATABASES_MANAGE

    @extend_schema(
        tags=TAG,
        summary="Restore a school from this backup (Super Admin)",
        request=RestoreInputSerializer,
    )
    def post(self, request, backup_id):
        from .tasks import restore_school

        _super_admin(self)
        _ready()
        backup = _backup(backup_id)
        if backup.school is None:
            raise ApiError(
                "The platform database is restored with the restore_backup "
                "command (docs/phase-11-backups.md).",
                code="platform_backup",
            )
        data = RestoreInputSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        _confirm(backup.school, data.validated_data["confirm_slug"])
        safety = data.validated_data["safety_backup"]
        restore = jobs.start_restore(backup.school, backup, by=self.staff.user, safety=safety)
        transaction.on_commit(lambda: restore_school.delay(restore.pk, safety))
        record_event(
            "backups.restore_started",
            actor=self.staff.user,
            target=backup.school,
            request=request,
            summary=f"From the backup of {backup.started_at:%d %b %Y %H:%M}"
            + ("" if safety else " (no safety backup)"),
        )
        return Response(restore_data(restore, log=True), status=status.HTTP_202_ACCEPTED)


class RestoreListView(ConsoleViewMixin, ListAPIView):
    permission_required = roles.DATABASES_MANAGE

    @extend_schema(
        tags=TAG,
        summary="Restores and drills",
        parameters=[OpenApiParameter("school"), OpenApiParameter("kind", enum=Restore.Kind.values)],
    )
    def get(self, request, *args, **kwargs):
        found = Restore.objects.select_related("school", "backup", "requested_by")
        if request.query_params.get("school"):
            found = found.filter(school__public_id=request.query_params["school"])
        if request.query_params.get("kind"):
            found = found.filter(kind=request.query_params["kind"])
        page = self.paginate_queryset(found)
        return self.get_paginated_response([restore_data(r) for r in page])


def _restore(restore_id) -> Restore:
    found = (
        Restore.objects.select_related("school__database_server", "backup")
        .filter(public_id=restore_id)
        .first()
    )
    if found is None:
        raise NotFoundError("That restore doesn’t exist.")
    return found


class RestoreDetailView(ConsoleViewMixin, APIView):
    permission_required = roles.DATABASES_MANAGE

    @extend_schema(tags=TAG, summary="Restore, with its log (poll while it runs)")
    def get(self, request, restore_id):
        return Response(restore_data(_restore(restore_id), log=True))


class UndoView(ConsoleViewMixin, APIView):
    permission_required = roles.DATABASES_MANAGE

    @extend_schema(tags=TAG, summary="Undo a restore (Super Admin)", request=ConfirmSerializer)
    def post(self, request, restore_id):
        _super_admin(self)
        restore = _restore(restore_id)
        data = ConfirmSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        _confirm(restore.school, data.validated_data["confirm_slug"])
        return Response(restore_data(jobs.undo(restore, by=self.staff.user), log=True))


class ArchiveView(ConsoleViewMixin, APIView):
    permission_required = roles.DATABASES_MANAGE

    @extend_schema(
        tags=TAG, summary="Archive a suspended school (Super Admin)", request=ConfirmSerializer
    )
    def post(self, request, school_id):
        from .tasks import archive_school

        _super_admin(self)
        school = _school(school_id)
        data = ConfirmSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        _confirm(school, data.validated_data["confirm_slug"])
        jobs.check_archivable(school)
        user_pk = self.staff.user.pk
        transaction.on_commit(lambda: archive_school.delay(school.pk, user_pk))
        record_event(
            "backups.archive_started",
            actor=self.staff.user,
            target=school,
            request=request,
            summary=school.database_name,
        )
        return Response({"queued": True}, status=status.HTTP_202_ACCEPTED)


class UnarchiveView(ConsoleViewMixin, APIView):
    permission_required = roles.DATABASES_MANAGE

    @extend_schema(
        tags=TAG,
        summary="Unarchive a school from its final backup (Super Admin)",
        request=ConfirmSerializer,
    )
    def post(self, request, school_id):
        from .tasks import restore_school

        _super_admin(self)
        _ready()
        school = _school(school_id)
        data = ConfirmSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        _confirm(school, data.validated_data["confirm_slug"])
        restore = jobs.start_unarchive(school, by=self.staff.user)
        transaction.on_commit(lambda: restore_school.delay(restore.pk, False))
        record_event(
            "backups.unarchive_started",
            actor=self.staff.user,
            target=school,
            request=request,
            summary=school.slug,
        )
        return Response(restore_data(restore, log=True), status=status.HTTP_202_ACCEPTED)


class PurgeView(ConsoleViewMixin, APIView):
    permission_required = roles.DATABASES_MANAGE

    @extend_schema(
        tags=TAG,
        summary="Delete an archived school's backups for good (Super Admin)",
        request=ConfirmSerializer,
    )
    def post(self, request, school_id):
        _super_admin(self)
        school = _school(school_id)
        data = ConfirmSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        _confirm(school, data.validated_data["confirm_slug"])
        if school.status != statuses.ARCHIVED:
            raise Conflict("Only archived schools can be purged.", code="not_archived")
        removed = jobs.purge(school, by=self.staff.user)
        return Response({"deleted_backups": removed})

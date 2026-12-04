"""Console API for schools and their databases (screens 03–06, 09, 15)."""

from django.conf import settings
from django.db import transaction
from django.db.models import Count, Q
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.generics import ListAPIView
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.audit.services import record_event
from apps.console import roles
from apps.console.authentication import ConsoleViewMixin
from apps.core.errors import ApiError, NotFoundError

from . import databases, lifecycle, rollouts, schema, services, statuses
from .console_serializers import (
    ProvisioningRunSerializer,
    SchoolCreateSerializer,
    SchoolDetailSerializer,
    SchoolListItemSerializer,
    SchoolUpdateSerializer,
    SuspendSerializer,
    slug_problem,
)
from .models import DatabaseServer, MigrationRollout, Plan, School

TAGS = {"schools": ["Console · schools"], "databases": ["Console · databases"]}


def _school(public_id) -> School:
    school = (
        School.objects.select_related("database_server", "subscription__plan", "onboarding_request")
        .filter(public_id=public_id)
        .first()
    )
    if school is None:
        raise NotFoundError("That school doesn’t exist.")
    return school


class SchoolListView(ConsoleViewMixin, ListAPIView):
    permission_required = {"GET": roles.SCHOOLS_VIEW, "POST": roles.SCHOOLS_MANAGE}
    serializer_class = SchoolListItemSerializer

    def get_queryset(self):
        params = self.request.query_params
        queryset = School.objects.select_related("subscription__plan", "database_server")
        if params.get("status") in statuses.LABELS:
            queryset = queryset.filter(status=params["status"])
        if params.get("plan"):
            queryset = queryset.filter(subscription__plan__code=params["plan"])
        if params.get("region"):
            queryset = queryset.filter(region=params["region"])
        search = (params.get("q") or "").strip()
        if search:
            queryset = queryset.filter(
                Q(name__icontains=search)
                | Q(slug__icontains=search)
                | Q(city__icontains=search)
                | Q(admin_email__icontains=search)
            )
        return queryset.order_by("name")

    @extend_schema(
        tags=TAGS["schools"],
        summary="Schools (screen 03)",
        parameters=[
            OpenApiParameter("q"),
            OpenApiParameter("status", enum=list(statuses.LABELS)),
            OpenApiParameter("plan", enum=["term", "yearly"]),
            OpenApiParameter("region"),
        ],
    )
    def get(self, request, *args, **kwargs):
        response = super().get(request, *args, **kwargs)
        counts = dict(School.objects.values_list("status").annotate(n=Count("id")).order_by())
        response.data["counts"] = {"all": sum(counts.values()), **counts}
        return response

    @extend_schema(
        tags=TAGS["schools"],
        summary="Create a school (screen 04)",
        request=SchoolCreateSerializer,
        responses={201: SchoolDetailSerializer},
    )
    def post(self, request):
        Plan.ensure_defaults()
        DatabaseServer.default()
        data = SchoolCreateSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        school, run = services.create_school(
            dict(data.validated_data), by=self.staff, request=request
        )
        body = SchoolDetailSerializer(_school(school.public_id)).data
        body["provisioning"] = ProvisioningRunSerializer(run).data if run else None
        return Response(body, status=status.HTTP_201_CREATED)


class SubdomainCheckView(ConsoleViewMixin, APIView):
    permission_required = roles.SCHOOLS_VIEW

    @extend_schema(
        tags=TAGS["schools"],
        summary="Is a subdomain free?",
        parameters=[OpenApiParameter("slug", required=True)],
    )
    def get(self, request):
        slug = (request.query_params.get("slug") or "").strip().lower()
        problem = slug_problem(slug)
        return Response(
            {
                "slug": slug,
                "available": problem is None,
                "reason": problem,
                "address": f"{slug}.{settings.TENANT_ROOT_DOMAIN}" if slug else "",
                "database_name": f"tenant_{slug.replace('-', '_')}" if problem is None else "",
            }
        )


class SchoolFormOptionsView(ConsoleViewMixin, APIView):
    """Everything screen 04 needs to draw its choices."""

    permission_required = roles.SCHOOLS_VIEW

    @extend_schema(tags=TAGS["schools"], summary="Choices for the create-school form")
    def get(self, request):
        from apps.onboarding.options import OPTIONAL_MODULES, SCHOOL_TYPES

        from . import pricing

        Plan.ensure_defaults()
        DatabaseServer.default()
        return Response(
            {
                "plans": [
                    {
                        "code": p.code,
                        "label": p.label,
                        "price_per_student": p.price_per_student,
                        "per": p.per,
                        "grace_days": p.grace_days,
                    }
                    for p in Plan.objects.filter(is_active=True, available_for_new=True)
                ],
                "trial_days": list(pricing.TRIAL_DAYS),
                "discounts": [
                    {"code": code, "label": label, "percent": percent}
                    for code, (label, percent) in pricing.DISCOUNTS.items()
                ],
                "servers": [
                    {"name": s.name, "label": str(s), "region": s.region}
                    for s in DatabaseServer.objects.filter(accepting_new_schools=True)
                ],
                "school_types": [{"value": v, "label": label} for v, label in SCHOOL_TYPES],
                "optional_modules": [{"id": v, "label": label} for v, label in OPTIONAL_MODULES],
                "schema_version": schema.current_release(),
            }
        )


class SchoolDetailView(ConsoleViewMixin, APIView):
    permission_required = {"GET": roles.SCHOOLS_VIEW, "PATCH": roles.SCHOOLS_MANAGE}

    @extend_schema(
        tags=TAGS["schools"], summary="A school (screen 06)", responses=SchoolDetailSerializer
    )
    def get(self, request, school_id):
        school = _school(school_id)
        size = (
            databases.size_bytes(school) if school.database_status != statuses.DB_PENDING else None
        )
        return Response(SchoolDetailSerializer(school, context={"database_size": size}).data)

    @extend_schema(
        tags=TAGS["schools"],
        summary="Edit a school's details or allowed modules",
        request=SchoolUpdateSerializer,
        responses=SchoolDetailSerializer,
    )
    def patch(self, request, school_id):
        school = _school(school_id)
        data = SchoolUpdateSerializer(data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        changes = []
        for field, value in data.validated_data.items():
            if getattr(school, field) != value:
                changes.append(field.replace("_", " "))
                setattr(school, field, value)
        if changes:
            school.save()
            record_event(
                "school.updated",
                actor=self.staff.user,
                target=school,
                summary="Changed " + ", ".join(changes),
                request=request,
            )
        return Response(SchoolDetailSerializer(_school(school_id)).data)


class ProvisioningView(ConsoleViewMixin, APIView):
    permission_required = {"GET": roles.SCHOOLS_VIEW, "POST": roles.SCHOOLS_MANAGE}

    @extend_schema(
        tags=TAGS["schools"],
        summary="Setup progress (screen 05); poll every 2 s",
        responses=ProvisioningRunSerializer,
    )
    def get(self, request, school_id):
        run = (
            _school(school_id)
            .provisioning_runs.select_related("school__subscription__plan")
            .first()
        )
        if run is None:
            raise NotFoundError("This school hasn’t been set up yet.")
        return Response(ProvisioningRunSerializer(run).data)

    @extend_schema(
        tags=TAGS["schools"],
        summary="Start setup (drafts) or retry from the failed step",
        request=None,
        responses={202: ProvisioningRunSerializer},
    )
    def post(self, request, school_id):
        school = _school(school_id)
        with transaction.atomic():
            run = services.start(
                School.objects.select_for_update().get(pk=school.pk), by=self.staff
            )
        record_event(
            "school.provisioning_started",
            actor=self.staff.user,
            target=school,
            summary="Started setup" if school.status == statuses.DRAFT else "Retried setup",
            request=request,
        )
        return Response(ProvisioningRunSerializer(run).data, status=status.HTTP_202_ACCEPTED)


class SuspendView(ConsoleViewMixin, APIView):
    permission_required = roles.SCHOOLS_MANAGE

    @extend_schema(
        tags=TAGS["schools"],
        summary="Suspend a school (screen 15)",
        request=SuspendSerializer,
        responses=SchoolDetailSerializer,
    )
    def post(self, request, school_id):
        school = _school(school_id)
        data = SuspendSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        values = data.validated_data
        if values["confirm_slug"].strip().lower() != school.slug:
            raise ApiError(
                "Type the school's subdomain exactly to confirm.", code="confirmation_mismatch"
            )
        suspended = lifecycle.suspend(
            school,
            reason=values["reason"],
            message=values["message"],
            until=values.get("until"),
            by=self.staff,
            notify=values["notify"],
            request=request,
        )
        body = SchoolDetailSerializer(_school(school_id)).data
        body["signed_out_sessions"] = suspended.signed_out_sessions
        return Response(body)


class ReactivateView(ConsoleViewMixin, APIView):
    permission_required = roles.SCHOOLS_MANAGE

    @extend_schema(
        tags=TAGS["schools"],
        summary="Lift a suspension",
        request=None,
        responses=SchoolDetailSerializer,
    )
    def post(self, request, school_id):
        lifecycle.reactivate(_school(school_id), by=self.staff, request=request)
        return Response(SchoolDetailSerializer(_school(school_id)).data)


class SchoolMigrateView(ConsoleViewMixin, APIView):
    permission_required = roles.DATABASES_MANAGE

    @extend_schema(tags=TAGS["databases"], summary="Run migrations for one school", request=None)
    def post(self, request, school_id):
        school = _school(school_id)
        if school.database_status == statuses.DB_PENDING:
            raise ApiError("This school has no database yet.", code="no_database")
        rollout = rollouts.start(schools=[school], by=self.staff.user)
        _queue_rollout(rollout)
        return Response(_rollout_body(rollout), status=status.HTTP_202_ACCEPTED)


# --- databases (screen 09) -----------------------------------------------------------------


def _queue_rollout(rollout: MigrationRollout) -> None:
    from .tasks import run_rollout

    transaction.on_commit(lambda: run_rollout.delay(rollout.pk))


def _rollout_body(rollout: MigrationRollout | None) -> dict | None:
    if rollout is None:
        return None
    failed = rollout.results.filter(status="failed").select_related("school")
    return {
        "id": str(rollout.pk),
        "release": rollout.release,
        "status": rollout.status,
        "started_at": rollout.created_at,
        "finished_at": rollout.finished_at,
        "started_by": rollout.started_by.full_name
        if rollout.started_by
        else rollout.started_by_label,
        **rollouts.summary(rollout),
        "failures": [
            {
                "database": r.school.database_name,
                "school": r.school.name,
                "error": r.error[:300],
                "stays_on": r.from_version,
            }
            for r in failed
        ],
    }


class DatabaseListView(ConsoleViewMixin, APIView):
    permission_required = roles.DATABASES_MANAGE

    @extend_schema(
        tags=TAGS["databases"],
        summary="School databases (screen 09)",
        parameters=[OpenApiParameter("server"), OpenApiParameter("status")],
    )
    def get(self, request):
        queryset = School.objects.select_related("database_server").exclude(
            database_status=statuses.DB_PENDING
        )
        if request.query_params.get("server"):
            queryset = queryset.filter(database_server__name=request.query_params["server"])
        if request.query_params.get("status") in statuses.DB_LABELS:
            queryset = queryset.filter(database_status=request.query_params["status"])
        from apps.backups import storage
        from apps.backups.models import Backup

        current = schema.current_fingerprint()
        schools = list(queryset.order_by("database_name"))
        sizes: dict[str, int] = {}
        by_server: dict[int, tuple] = {}
        for s in schools:
            if s.database_status != statuses.DB_ARCHIVED:
                server, names = by_server.setdefault(s.database_server_id, (s.database_server, []))
                names.append(s.database_name)
        for server, names in by_server.values():
            sizes.update(databases.sizes(server, names))
        last = {}
        for backup in (
            Backup.objects.filter(school__in=schools, status=Backup.Status.SUCCEEDED)
            .order_by("school_id", "-started_at")
            .distinct("school_id")
        ):
            last[backup.school_id] = backup
        return Response(
            {
                "current_release": schema.current_release(),
                "backups": storage.describe(),
                "backups_configured": storage.configured(),
                "databases": [
                    {
                        "database": s.database_name,
                        "school": s.name,
                        "school_id": str(s.public_id),
                        "server": "archive"
                        if s.database_status == statuses.DB_ARCHIVED
                        else s.database_server.name,
                        "size_bytes": sizes.get(s.database_name),
                        "schema_version": s.schema_version,
                        "up_to_date": s.schema_fingerprint == current,
                        "status": s.database_status,
                        "status_label": s.get_database_status_display(),
                        "migrated_at": s.migrated_at,
                        "last_backup_at": last[s.pk].started_at if s.pk in last else None,
                        "last_backup_id": str(last[s.pk].public_id) if s.pk in last else None,
                    }
                    for s in schools
                ],
            }
        )


class ServerListView(ConsoleViewMixin, APIView):
    permission_required = roles.DATABASES_MANAGE

    @extend_schema(tags=TAGS["databases"], summary="Database servers ('clusters')")
    def get(self, request):
        from apps.backups import storage

        DatabaseServer.default()
        servers = DatabaseServer.objects.annotate(
            schools=Count("school", filter=~Q(school__database_status=statuses.DB_PENDING))
        )
        return Response(
            [
                {
                    "name": s.name,
                    "label": str(s),
                    "region": s.region,
                    "schools": s.schools,
                    "accepting_new_schools": s.accepting_new_schools,
                    "backups": "Render point-in-time recovery, plus " + storage.describe()
                    if storage.configured()
                    else "Render point-in-time recovery",
                }
                for s in servers
            ]
        )


class RolloutView(ConsoleViewMixin, APIView):
    permission_required = roles.DATABASES_MANAGE

    @extend_schema(
        tags=TAGS["databases"], summary="Roll migrations out to every school", request=None
    )
    def post(self, request):
        if MigrationRollout.objects.filter(status=MigrationRollout.Status.RUNNING).exists():
            raise ApiError("A rollout is already running.", code="already_running", status=409)
        with transaction.atomic():
            rollout = rollouts.start(by=self.staff.user)
            _queue_rollout(rollout)
        return Response(_rollout_body(rollout), status=status.HTTP_202_ACCEPTED)


class LatestRolloutView(ConsoleViewMixin, APIView):
    permission_required = roles.DATABASES_MANAGE

    @extend_schema(tags=TAGS["databases"], summary="The latest rollout and its failures")
    def get(self, request):
        return Response(_rollout_body(MigrationRollout.objects.first()))


class RetryFailedView(ConsoleViewMixin, APIView):
    permission_required = roles.DATABASES_MANAGE

    @extend_schema(tags=TAGS["databases"], summary="Retry the databases that failed", request=None)
    def post(self, request, rollout_id):
        rollout = MigrationRollout.objects.filter(pk=rollout_id).first()
        if rollout is None:
            raise NotFoundError("That rollout doesn’t exist.")
        with transaction.atomic():
            count = rollouts.retry_failed(rollout)
            if count:
                MigrationRollout.objects.filter(pk=rollout.pk).update(
                    status=MigrationRollout.Status.RUNNING, finished_at=None
                )
                _queue_rollout(rollout)
        rollout.refresh_from_db()
        return Response(_rollout_body(rollout), status=status.HTTP_202_ACCEPTED)

"""Console API for join requests (screens 11, 12, 16)."""

from datetime import datetime, time, timedelta

from django.db.models import Avg, Count, DurationField, ExpressionWrapper, F, Q, QuerySet
from django.http import StreamingHttpResponse
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.generics import ListAPIView
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.audit.actions import describe
from apps.audit.models import AuditEvent
from apps.audit.services import record_event
from apps.console import roles
from apps.console.authentication import ConsoleViewMixin
from apps.console.selectors import staff_member, staff_with_permission
from apps.console.serializers import staff_ref
from apps.console.services.team import mark_requests_seen
from apps.core.csvexport import csv_rows
from apps.core.errors import ApiError, NotFoundError

from . import options, pipeline, stages
from .console_serializers import (
    AssignSerializer,
    DemoCreateSerializer,
    DemoSerializer,
    NoteCreateSerializer,
    NoteSerializer,
    RequestDetailSerializer,
    RequestListItemSerializer,
    TransitionSerializer,
)
from .models import Demo, OnboardingRequest

TAGS = ["Console · onboarding"]
EXPORT_LIMIT = 10_000
ORDERINGS = {
    "received": "created_at",
    "-received": "-created_at",
    "school": "school_name",
    "-school": "-school_name",
    "stage": "status",
    "-stage": "-status",
}


def _get(public_id) -> OnboardingRequest:
    request_obj = (
        OnboardingRequest.objects.select_related("owner", "owner__staff_account")
        .prefetch_related("demos__host__staff_account")
        .filter(public_id=public_id)
        .first()
    )
    if request_obj is None:
        raise NotFoundError("That request doesn’t exist.")
    return request_obj


def _parse_day(value: str | None, field: str):
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError as error:
        raise ApiError(f"Use YYYY-MM-DD for {field}.", code="invalid_filter") from error


def filtered_requests(params, staff) -> QuerySet[OnboardingRequest]:
    """Screen 11's tabs, search and "Assigned to" filter. Shared by the list and the export."""
    queryset = OnboardingRequest.objects.select_related("owner", "owner__staff_account")
    stage = params.get("stage")
    if stage and stage != "all":
        if stage not in stages.LABELS:
            raise ApiError("Unknown stage.", code="invalid_filter")
        queryset = queryset.filter(status=stage)
    owner = params.get("owner")
    if owner == "me":
        queryset = queryset.filter(owner=staff.user)
    elif owner == "none":
        queryset = queryset.filter(owner__isnull=True)
    elif owner:
        account = staff_member(owner)
        queryset = queryset.filter(owner=account.user) if account else queryset.none()
    search = (params.get("q") or "").strip()
    if search:
        queryset = queryset.filter(
            Q(school_name__icontains=search)
            | Q(reference__iexact=search)
            | Q(contact_name__icontains=search)
            | Q(contact_email__icontains=search)
            | Q(contact_phone__icontains=search.replace(" ", "").lstrip("0"))
            | Q(city__icontains=search)
        )
    after = _parse_day(params.get("received_after"), "received_after")
    before = _parse_day(params.get("received_before"), "received_before")
    if after:
        queryset = queryset.filter(created_at__date__gte=after)
    if before:
        queryset = queryset.filter(created_at__date__lte=before)
    ordering = ORDERINGS.get(params.get("ordering") or "-received", "-created_at")
    return queryset.order_by(ordering, "-id")


class RequestListView(ConsoleViewMixin, ListAPIView):
    permission_required = roles.ONBOARDING_VIEW
    serializer_class = RequestListItemSerializer

    def get_queryset(self):
        return filtered_requests(self.request.query_params, self.staff)

    @extend_schema(
        tags=TAGS,
        summary="Join requests (filter, search, page)",
        parameters=[
            OpenApiParameter("stage", enum=["all", *stages.LABELS]),
            OpenApiParameter("owner", description='"me", "none" or a team member\'s id'),
            OpenApiParameter("q", description="School, reference, contact, email, phone or town"),
            OpenApiParameter("received_after", description="YYYY-MM-DD"),
            OpenApiParameter("received_before", description="YYYY-MM-DD"),
            OpenApiParameter("ordering", enum=list(ORDERINGS)),
        ],
    )
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)


class RequestSummaryView(ConsoleViewMixin, APIView):
    permission_required = roles.ONBOARDING_VIEW

    @extend_schema(tags=TAGS, summary="Counts for the tabs and the cards on screen 11")
    def get(self, request):
        counts = dict(
            OnboardingRequest.objects.values_list("status").annotate(n=Count("id")).order_by()
        )
        by_stage = {stage: counts.get(stage, 0) for stage in stages.LABELS}
        seen_at = self.staff.requests_seen_at
        new_since = OnboardingRequest.objects.filter(status=stages.NEW)
        if seen_at:
            new_since = new_since.filter(created_at__gt=seen_at)
        month_start = timezone.localtime().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        live = OnboardingRequest.objects.filter(school_created_at__isnull=False).aggregate(
            average=Avg(
                ExpressionWrapper(
                    F("school_created_at") - F("created_at"), output_field=DurationField()
                )
            )
        )["average"]
        return Response(
            {
                "counts": {"all": sum(by_stage.values()), **by_stage},
                "new_since_last_seen": new_since.count(),
                "in_progress": sum(by_stage[s] for s in stages.IN_PROGRESS),
                "approved_this_month": OnboardingRequest.objects.filter(
                    approved_at__gte=month_start
                ).count(),
                "average_days_to_live": round(live.total_seconds() / 86400, 1) if live else None,
                "team": [
                    staff_ref(account.user)
                    for account in staff_with_permission(roles.ONBOARDING_MANAGE)
                ],
            }
        )


class RequestMarkSeenView(ConsoleViewMixin, APIView):
    permission_required = roles.ONBOARDING_VIEW

    @extend_schema(
        tags=TAGS,
        summary="I've looked at the list (resets 'new since you last looked')",
        request=None,
        responses={204: None},
    )
    def post(self, request):
        mark_requests_seen(self.staff)
        return Response(status=status.HTTP_204_NO_CONTENT)


class RequestExportView(ConsoleViewMixin, APIView):
    permission_required = roles.ONBOARDING_EXPORT

    @extend_schema(tags=TAGS, summary="Download the filtered list as CSV", responses={200: str})
    def get(self, request):
        queryset = filtered_requests(request.query_params, self.staff)
        total = queryset.count()
        if total > EXPORT_LIMIT:
            raise ApiError(
                f"That's {total:,} requests. Narrow the filters to {EXPORT_LIMIT:,} or fewer.",
                code="export_too_large",
            )
        record_event(
            "onboarding_requests.exported",
            actor=self.staff.user,
            summary=f"Exported {total} join request{'s' if total != 1 else ''} as CSV",
            metadata={"filters": dict(request.query_params.lists())},
            request=request,
        )
        header = [
            "Reference",
            "Received",
            "Stage",
            "School",
            "Type",
            "Region",
            "City",
            "Students",
            "Campuses",
            "Contact",
            "Role",
            "Phone",
            "Email",
            "WhatsApp OK",
            "Plan",
            "Optional modules",
            "Uses today",
            "Wants to start",
            "Talk by",
            "Preferred date",
            "Preferred time",
            "Owner",
        ]
        rows = (
            [
                r.reference,
                timezone.localtime(r.created_at).strftime("%Y-%m-%d %H:%M"),
                r.get_status_display(),
                r.school_name,
                options.label(options.SCHOOL_TYPES, r.school_type),
                r.region,
                r.city,
                options.label(options.STUDENT_BANDS, r.student_band),
                options.label(options.CAMPUS_COUNTS, r.campuses),
                r.contact_name,
                options.label(options.CONTACT_ROLES, r.contact_role),
                r.contact_phone,
                r.contact_email,
                "Yes" if r.whatsapp_ok else "No",
                options.label(options.PLAN_CHOICES, r.plan),
                ", ".join(r.optional_module_labels),
                options.label(options.CURRENT_SYSTEMS, r.current_system),
                options.label(options.START_TERMS, r.start_term),
                options.label(options.CONTACT_METHODS, r.contact_method),
                r.preferred_date.isoformat() if r.preferred_date else "",
                options.label(options.CALL_TIMES, r.preferred_time),
                r.owner.full_name if r.owner else "",
            ]
            for r in queryset.iterator(chunk_size=500)
        )
        stamp = timezone.localtime().strftime("%Y-%m-%d")
        response = StreamingHttpResponse(
            csv_rows(header, rows), content_type="text/csv; charset=utf-8"
        )
        response["Content-Disposition"] = f'attachment; filename="join-requests-{stamp}.csv"'
        return response


class RequestDetailView(ConsoleViewMixin, APIView):
    permission_required = roles.ONBOARDING_VIEW

    @extend_schema(
        tags=TAGS, summary="A join request (screen 12)", responses=RequestDetailSerializer
    )
    def get(self, request, request_id):
        return Response(RequestDetailSerializer(_get(request_id)).data)


class RequestAssignView(ConsoleViewMixin, APIView):
    permission_required = roles.ONBOARDING_MANAGE

    @extend_schema(
        tags=TAGS,
        summary="Assign an owner ('me', a team member, or null)",
        request=AssignSerializer,
        responses=RequestDetailSerializer,
    )
    def post(self, request, request_id):
        data = AssignSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        owner = pipeline.owner_from(data.validated_data["owner"], by=self.staff)
        pipeline.assign(_get(request_id), owner, by=self.staff, request=request)
        return Response(RequestDetailSerializer(_get(request_id)).data)


class RequestTransitionView(ConsoleViewMixin, APIView):
    permission_required = roles.ONBOARDING_MANAGE

    @extend_schema(
        tags=TAGS,
        summary="Move to another stage",
        request=TransitionSerializer,
        responses=RequestDetailSerializer,
    )
    def post(self, request, request_id):
        data = TransitionSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        pipeline.change_stage(
            _get(request_id),
            data.validated_data["to"],
            by=self.staff,
            expected=data.validated_data.get("expected_stage"),
            reason=data.validated_data.get("reason", ""),
            request=request,
        )
        return Response(RequestDetailSerializer(_get(request_id)).data)


class RequestNotesView(ConsoleViewMixin, APIView):
    permission_required = {"GET": roles.ONBOARDING_VIEW, "POST": roles.ONBOARDING_MANAGE}

    @extend_schema(tags=TAGS, summary="Internal notes", responses=NoteSerializer(many=True))
    def get(self, request, request_id):
        notes = _get(request_id).internal_notes.select_related("author__staff_account")
        return Response(NoteSerializer(notes, many=True).data)

    @extend_schema(
        tags=TAGS,
        summary="Add an internal note",
        request=NoteCreateSerializer,
        responses={201: NoteSerializer},
    )
    def post(self, request, request_id):
        data = NoteCreateSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        note = pipeline.add_note(
            _get(request_id), data.validated_data["body"], by=self.staff, request=request
        )
        return Response(NoteSerializer(note).data, status=status.HTTP_201_CREATED)


class RequestActivityView(ConsoleViewMixin, APIView):
    permission_required = roles.ONBOARDING_VIEW

    @extend_schema(tags=TAGS, summary="Everything that happened to this request, newest first")
    def get(self, request, request_id):
        request_obj = _get(request_id)
        events = (
            AuditEvent.objects.filter(
                target_type=OnboardingRequest._meta.label_lower, target_id=str(request_obj.pk)
            )
            .select_related("actor")
            .order_by("-occurred_at", "-id")[:200]
        )
        return Response(
            [
                {
                    "id": event.pk,
                    "occurred_at": event.occurred_at,
                    "action": event.action,
                    "action_label": describe(event.action).label,
                    "who": event.actor.full_name if event.actor else event.actor_label or "System",
                    "summary": event.summary,
                }
                for event in events
            ]
        )


class HostsView(ConsoleViewMixin, APIView):
    """People who can host a demo, with what they already have booked that day."""

    permission_required = roles.ONBOARDING_MANAGE

    @extend_schema(
        tags=TAGS,
        summary="Demo hosts and their bookings on a day",
        parameters=[OpenApiParameter("date", description="YYYY-MM-DD")],
    )
    def get(self, request):
        day = _parse_day(request.query_params.get("date"), "date") or timezone.localdate()
        start = timezone.make_aware(datetime.combine(day, time.min))
        end = start + timedelta(days=1)
        hosts = []
        for account in staff_with_permission(roles.ONBOARDING_MANAGE):
            booked = Demo.objects.filter(
                host=account.user,
                status=Demo.Status.SCHEDULED,
                starts_at__gte=start,
                starts_at__lt=end,
            ).order_by("starts_at")
            hosts.append(
                {
                    **staff_ref(account.user),
                    "role_label": account.role_label,
                    "booked": [
                        {"starts_at": demo.starts_at, "ends_at": demo.ends_at} for demo in booked
                    ],
                }
            )
        return Response({"date": day, "hosts": hosts})


class RequestDemosView(ConsoleViewMixin, APIView):
    permission_required = {"GET": roles.ONBOARDING_VIEW, "POST": roles.ONBOARDING_MANAGE}

    @extend_schema(tags=TAGS, summary="Demos for this request", responses=DemoSerializer(many=True))
    def get(self, request, request_id):
        demos = _get(request_id).demos.select_related("host__staff_account")
        return Response(DemoSerializer(demos, many=True).data)

    @extend_schema(
        tags=TAGS,
        summary="Book a demo (screen 16)",
        request=DemoCreateSerializer,
        responses={201: DemoSerializer},
    )
    def post(self, request, request_id):
        data = DemoCreateSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        values = dict(data.validated_data)
        host = staff_member(values.pop("host"), permission=roles.ONBOARDING_MANAGE)
        if host is None:
            raise ApiError("Choose a host from the team.", code="invalid_host")
        demo = pipeline.schedule_demo(
            _get(request_id), by=self.staff, host=host, request=request, **values
        )
        return Response(DemoSerializer(demo).data, status=status.HTTP_201_CREATED)


class DemoCancelView(ConsoleViewMixin, APIView):
    permission_required = roles.ONBOARDING_MANAGE

    @extend_schema(tags=TAGS, summary="Cancel a demo", request=None, responses=DemoSerializer)
    def post(self, request, demo_id):
        demo = Demo.objects.select_related("request", "host").filter(public_id=demo_id).first()
        if demo is None:
            raise NotFoundError("That demo doesn’t exist.")
        return Response(
            DemoSerializer(pipeline.cancel_demo(demo, by=self.staff, request=request)).data
        )


def suggested_slug(name: str) -> str:
    """'St. Monica’s Prep School' → 'stmonicasprep' (free, and not reserved)."""
    import re

    from apps.tenancy.console_serializers import slug_problem

    words = re.sub(r"[^a-z0-9 ]+", "", name.lower().replace("-", " ")).split()
    filler = {"school", "the", "academy", "international", "complex", "basic", "and", "of"}
    core = [w for w in words if w not in filler] or words or ["school"]
    base = "".join(core)[:30] or "school"
    candidate, n = base, 2
    while slug_problem(candidate) and n < 100:
        candidate, n = f"{base}{n}", n + 1
    return candidate


class RequestSchoolDraftView(ConsoleViewMixin, APIView):
    """'Approve & create school': the create-school form, filled in from the request."""

    permission_required = roles.SCHOOLS_MANAGE

    @extend_schema(tags=TAGS, summary="Create-school form values for this request")
    def get(self, request, request_id):
        from .estimates import TYPICAL_STUDENTS

        r = _get(request_id)
        return Response(
            {
                "name": r.school_name,
                "school_type": r.school_type,
                "region": r.region,
                "city": r.city,
                "official_email": r.contact_email,
                "phone": r.contact_phone,
                "slug": suggested_slug(r.school_name),
                "admin": {
                    "full_name": r.contact_name,
                    "email": r.contact_email,
                    "phone": r.contact_phone,
                },
                "send_invitation": True,
                "subscription": {
                    "plan": r.plan if r.plan in ("term", "yearly") else "term",
                    "estimated_students": TYPICAL_STUDENTS.get(r.student_band, 100),
                    "trial_days": 14,
                    "discount": "none",
                },
                "allowed_modules": r.optional_modules,
                "seed_defaults": True,
                "onboarding_request": str(r.public_id),
            }
        )

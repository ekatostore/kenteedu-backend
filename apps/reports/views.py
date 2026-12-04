"""Reports & analytics (screen 04/06): the catalogue, downloads and scheduled reports."""

from django.http import HttpResponse
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access.authentication import SchoolViewMixin
from apps.core.errors import ApiError, NotFoundError
from apps.timetable.services import term_for

from . import services
from .models import ScheduledReport
from .registry import REPORTS, Table

TAG = ["School · reports"]


class CatalogueView(SchoolViewMixin, APIView):
    """Everyone sees only the reports their role may download."""

    @extend_schema(tags=TAG, summary="The reports I can download")
    def get(self, request):
        return Response(
            {"sections": services.catalogue_for(self.account, self.school.enabled_modules)}
        )


class DownloadView(SchoolViewMixin, APIView):
    @extend_schema(
        tags=TAG,
        summary="Download a report",
        parameters=[
            OpenApiParameter("term", description="Term id (default: current)"),
            OpenApiParameter("class", description="Class id (some reports need one)"),
            OpenApiParameter("period", enum=["term", "year"]),
            # Not "format": DRF keeps ?format= for picking its own renderer
            # and answers 404 to any value it has no renderer for.
            OpenApiParameter("output", enum=["csv", "pdf"]),
        ],
        responses={(200, "text/csv"): bytes, (200, "application/pdf"): bytes},
    )
    def get(self, request, key):
        report = services.get(key, self.account, self.school.enabled_modules)
        term = term_for(request.query_params.get("term"))
        params = {
            k: request.query_params[k] for k in ("class", "period") if request.query_params.get(k)
        }
        if request.query_params.get("output"):
            params["format"] = request.query_params["output"]
        result, fmt = services.run(report, self.account, term, params)
        services.audit(report, self.account, term, request=request._request)
        if fmt == "pdf":
            response = HttpResponse(result, content_type="application/pdf")
            name = report.key.replace("_", "-")
            response["Content-Disposition"] = f'attachment; filename="{name}.pdf"'
            return response
        if not isinstance(result, Table):  # a builder broke its contract
            raise ApiError("This report couldn’t be made.", code="report_failed", status=500)
        response = HttpResponse(services.as_csv(result), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="{result.name}.csv"'
        return response


class ScheduleInput(serializers.Serializer):
    report = serializers.ChoiceField(list(REPORTS))
    params = serializers.DictField(required=False)
    frequency = serializers.ChoiceField(ScheduledReport.Frequency.values)
    weekday = serializers.IntegerField(required=False, min_value=0, max_value=6)
    day_of_month = serializers.IntegerField(required=False, min_value=1, max_value=28)
    recipients = serializers.ListField(
        child=serializers.EmailField(), min_length=1, max_length=services.MAX_RECIPIENTS
    )
    active = serializers.BooleanField(default=True)

    def validate_params(self, value):
        return {k: str(v) for k, v in value.items() if k in ("class", "period")}


def schedule_data(s: ScheduledReport) -> dict:
    return {
        "id": str(s.public_id),
        "report": s.report,
        "title": REPORTS[s.report].title if s.report in REPORTS else s.report,
        "params": s.params,
        "frequency": s.frequency,
        "weekday": s.weekday,
        "day_of_month": s.day_of_month,
        "recipients": s.recipients,
        "active": s.active,
        "owner": s.owner.user.full_name,
        "last_sent_on": s.last_sent_on,
        "last_error": s.last_error,
    }


def _mine(view):
    found = ScheduledReport.objects.select_related("owner__user")
    if view.account.role.data_scope != "all":
        found = found.filter(owner=view.account)
    return found


class ScheduleListView(SchoolViewMixin, APIView):
    @extend_schema(tags=TAG, summary="Scheduled reports")
    def get(self, request):
        return Response([schedule_data(s) for s in _mine(self)])

    @extend_schema(tags=TAG, summary="Email a report weekly or monthly", request=ScheduleInput)
    def post(self, request):
        data = ScheduleInput(data=request.data)
        data.is_valid(raise_exception=True)
        schedule = services.save(
            dict(data.validated_data),
            account=self.account,
            enabled=self.school.enabled_modules,
            request=request._request,
        )
        return Response(schedule_data(schedule), status=status.HTTP_201_CREATED)


def _schedule(view, schedule_id) -> ScheduledReport:
    found = _mine(view).filter(public_id=schedule_id).first()
    if found is None:
        raise NotFoundError("That scheduled report doesn’t exist.")
    return found


class ScheduleDetailView(SchoolViewMixin, APIView):
    @extend_schema(tags=TAG, summary="Change a scheduled report", request=ScheduleInput)
    def patch(self, request, schedule_id):
        schedule = _schedule(self, schedule_id)
        data = ScheduleInput(data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        schedule = services.save(
            dict(data.validated_data),
            account=self.account,
            enabled=self.school.enabled_modules,
            schedule=schedule,
            request=request._request,
        )
        return Response(schedule_data(schedule))

    @extend_schema(tags=TAG, summary="Stop a scheduled report")
    def delete(self, request, schedule_id):
        _schedule(self, schedule_id).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class SendNowView(SchoolViewMixin, APIView):
    @extend_schema(tags=TAG, summary="Send a scheduled report now (to check it)", request=None)
    def post(self, request, schedule_id):
        schedule = _schedule(self, schedule_id)
        schedule.last_sent_on = None  # sending again today is the point
        if not services.send(schedule, self.school):
            raise ApiError(schedule.last_error or "The report couldn’t be sent.", code="not_sent")
        return Response(schedule_data(schedule))

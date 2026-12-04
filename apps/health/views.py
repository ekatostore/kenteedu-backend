"""Health API (school addresses; the optional Health module): sick-bay visits and alerts."""

from django.db.models import Q
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access.authentication import SchoolViewMixin
from apps.core.errors import ApiError, NotFoundError
from apps.core.pagination import PagePagination
from apps.people.services.students import current_classes

from . import serializers as s
from . import services
from .models import ClinicVisit

TAG = ["Health"]


def _query(serializer_class, data):
    found = serializer_class(data=data)
    found.is_valid(raise_exception=True)
    return found.validated_data


def _visit(view, visit_id) -> ClinicVisit:
    found = services.visible(view.account).filter(public_id=visit_id).first()
    if found is None:
        raise NotFoundError("We couldn’t find that visit, or it isn’t yours to open.")
    return found


def _rows(view, visits) -> list[dict]:
    visits = list(visits)
    classes = current_classes(v.student_id for v in visits)
    full = services.records(view.account)
    return [
        s.visit_data(v, classes=classes, full=full, can_change=services.can_change(view.account, v))
        for v in visits
    ]


class VisitListView(SchoolViewMixin, APIView):
    permission_required = {"GET": ("health", "view"), "POST": ("health", "create")}

    @extend_schema(
        tags=TAG,
        summary="Sick-bay visits",
        parameters=[
            OpenApiParameter("student"),
            OpenApiParameter("class"),
            OpenApiParameter("outcome", enum=ClinicVisit.Outcome.values),
            OpenApiParameter("start", description="From this day (YYYY-MM-DD)"),
            OpenApiParameter("end", description="Up to this day"),
            OpenApiParameter("q", description="Student name or admission number"),
            OpenApiParameter("page"),
        ],
    )
    def get(self, request):
        params = request.query_params
        visits = services.visible(self.account)
        if params.get("student"):
            visits = visits.filter(student__public_id=params["student"])
        if params.get("class"):
            visits = visits.filter(
                student__enrollments__school_class__public_id=params["class"]
            ).distinct()
        if params.get("outcome"):
            visits = visits.filter(outcome=params["outcome"])
        if params.get("start"):
            visits = visits.filter(visited_at__date__gte=params["start"])
        if params.get("end"):
            visits = visits.filter(visited_at__date__lte=params["end"])
        if params.get("q"):
            words = Q()
            for word in params["q"].split()[:4]:
                words &= (
                    Q(student__first_name__icontains=word)
                    | Q(student__middle_name__icontains=word)
                    | Q(student__last_name__icontains=word)
                    | Q(student__admission_number__icontains=word)
                )
            visits = visits.filter(words)
        today = timezone.localdate()
        summary = {
            "today": visits.filter(visited_at__date=today).count(),
            "sent_home_or_referred": visits.filter(outcome__in=services.ALWAYS_SHARED).count(),
            "total": visits.count(),
        }
        paginator = PagePagination()
        page = paginator.paginate_queryset(visits.order_by("-visited_at"), request, view=self)
        response = paginator.get_paginated_response(_rows(self, page))
        response.data["summary"] = summary
        response.data["can_record"] = services.records(self.account)
        return response

    @extend_schema(tags=TAG, summary="Record a visit", request=s.VisitInputSerializer)
    def post(self, request):
        values = dict(_query(s.VisitInputSerializer, request.data))
        student = values.pop("student")
        visit = services.record(
            self.account, student, values, school=self.school, request=request._request
        )
        return Response(_rows(self, [visit])[0], status=status.HTTP_201_CREATED)


class VisitDetailView(SchoolViewMixin, APIView):
    permission_required = {
        "GET": ("health", "view"),
        "PATCH": ("health", "edit"),
        "DELETE": ("health", "edit"),
    }

    @extend_schema(tags=TAG, summary="A sick-bay visit")
    def get(self, request, visit_id):
        return Response(_rows(self, [_visit(self, visit_id)])[0])

    @extend_schema(tags=TAG, summary="Change a visit", request=s.VisitUpdateSerializer)
    def patch(self, request, visit_id):
        visit = _visit(self, visit_id)
        values = _query(s.VisitUpdateSerializer, request.data)
        services.update(self.account, visit, values, school=self.school, request=request._request)
        return Response(_rows(self, [_visit(self, visit_id)])[0])

    @extend_schema(tags=TAG, summary="Delete a visit")
    def delete(self, request, visit_id):
        services.delete(self.account, _visit(self, visit_id), request=request._request)
        return Response(status=status.HTTP_204_NO_CONTENT)


class AlertsView(SchoolViewMixin, APIView):
    permission_required = ("health", "view")

    @extend_schema(
        tags=TAG,
        summary="Students with allergies or conditions",
        parameters=[OpenApiParameter("class")],
    )
    def get(self, request):
        if self.account.role.data_scope in {"own_children", "self"}:
            raise ApiError("Health alerts are for staff.", code="permission_denied", status=403)
        found = services.alerts(self.account, class_id=request.query_params.get("class"))
        classes = current_classes(student.pk for student, _ in found)
        return Response(
            {
                "count": len(found),
                "results": [
                    {
                        "student": {
                            "id": str(student.public_id),
                            "full_name": student.full_name,
                            "admission_number": student.admission_number,
                            "class_name": classes[student.pk].name if student.pk in classes else "",
                        },
                        "blood_group": health.blood_group,
                        "allergies": health.allergies,
                        "conditions": health.conditions,
                        "emergency_phone": health.emergency_phone,
                    }
                    for student, health in found
                ],
            }
        )

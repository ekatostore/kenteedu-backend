"""Discipline API (school addresses; the optional Discipline module)."""

from django.db.models import Q
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access.authentication import SchoolViewMixin
from apps.core.errors import NotFoundError
from apps.core.pagination import PagePagination
from apps.people.services.students import current_classes
from apps.timetable.services import term_for

from . import serializers as s
from . import services
from .models import Incident, IncidentType

TAG = ["Discipline"]
VIEW, CREATE, EDIT, DELETE = (
    ("discipline", "view"),
    ("discipline", "create"),
    ("discipline", "edit"),
    ("discipline", "delete"),
)


def _query(serializer_class, data):
    found = serializer_class(data=data)
    found.is_valid(raise_exception=True)
    return found.validated_data


def _incident(view, incident_id) -> Incident:
    found = services.visible(view.account).filter(public_id=incident_id).first()
    if found is None:
        raise NotFoundError("We couldn’t find that record, or it isn’t yours to open.")
    return found


def _rows(view, incidents) -> list[dict]:
    incidents = list(incidents)
    classes = current_classes(i.student_id for i in incidents)
    return [
        s.incident_data(
            i,
            account=view.account,
            classes=classes,
            can_change=services.can_change(view.account, i),
        )
        for i in incidents
    ]


class OptionsView(SchoolViewMixin, APIView):
    permission_required = VIEW

    @extend_schema(tags=TAG, summary="Types, actions and what you may do")
    def get(self, request):
        manages = services.manages(self.account)
        return Response(
            {
                "types": [s.type_data(t) for t in services.types(include_off=manages)],
                "actions": [
                    {
                        "key": key,
                        "label": label,
                        "allowed": manages or key in services.MINOR_ACTIONS,
                        "always_shared": key in services.ALWAYS_SHARED,
                    }
                    for key, label in Incident.Action.choices
                ],
                "manages": manages,
                "can_record": "create" in self.account.permission_map().get("discipline", []),
            }
        )


class IncidentListView(SchoolViewMixin, APIView):
    permission_required = {"GET": VIEW, "POST": CREATE}

    @extend_schema(
        tags=TAG,
        summary="Discipline records",
        parameters=[
            OpenApiParameter("term"),
            OpenApiParameter("student"),
            OpenApiParameter("class"),
            OpenApiParameter("type"),
            OpenApiParameter("status", enum=Incident.Status.values),
            OpenApiParameter("action", enum=Incident.Action.values),
            OpenApiParameter("q"),
            OpenApiParameter("page"),
        ],
    )
    def get(self, request):
        params = request.query_params
        incidents = services.visible(self.account)
        if params.get("student"):
            incidents = incidents.filter(student__public_id=params["student"])
        elif params.get("term") != "all" and self.account.role.data_scope not in {
            "own_children",
            "self",
        }:
            incidents = incidents.filter(term=term_for(params.get("term")))
        if params.get("class"):
            incidents = incidents.filter(
                student__enrollments__school_class__public_id=params["class"]
            ).distinct()
        if params.get("type"):
            incidents = incidents.filter(incident_type__public_id=params["type"])
        if params.get("status"):
            incidents = incidents.filter(status=params["status"])
        if params.get("action"):
            incidents = incidents.filter(action=params["action"])
        if params.get("q"):
            words = Q()
            for word in params["q"].split()[:4]:
                words &= (
                    Q(student__first_name__icontains=word)
                    | Q(student__middle_name__icontains=word)
                    | Q(student__last_name__icontains=word)
                    | Q(student__admission_number__icontains=word)
                    | Q(description__icontains=word)
                )
            incidents = incidents.filter(words)
        figures = services.summary(incidents)
        paginator = PagePagination()
        page = paginator.paginate_queryset(
            incidents.order_by("-occurred_on", "-created_at"), request, view=self
        )
        response = paginator.get_paginated_response(_rows(self, page))
        response.data["summary"] = figures
        return response

    @extend_schema(tags=TAG, summary="Record an incident", request=s.IncidentInputSerializer)
    def post(self, request):
        values = dict(_query(s.IncidentInputSerializer, request.data))
        students = values.pop("students")
        made = services.record(
            self.account, students, values, school=self.school, request=request._request
        )
        return Response({"results": _rows(self, made)}, status=status.HTTP_201_CREATED)


class IncidentDetailView(SchoolViewMixin, APIView):
    permission_required = {"GET": VIEW, "PATCH": EDIT, "DELETE": DELETE}

    @extend_schema(tags=TAG, summary="A discipline record")
    def get(self, request, incident_id):
        return Response(_rows(self, [_incident(self, incident_id)])[0])

    @extend_schema(tags=TAG, summary="Change a record", request=s.IncidentUpdateSerializer)
    def patch(self, request, incident_id):
        incident = _incident(self, incident_id)
        values = _query(s.IncidentUpdateSerializer, request.data)
        services.update(
            self.account, incident, values, school=self.school, request=request._request
        )
        return Response(_rows(self, [_incident(self, incident_id)])[0])

    @extend_schema(tags=TAG, summary="Delete a record")
    def delete(self, request, incident_id):
        services.delete(self.account, _incident(self, incident_id), request=request._request)
        return Response(status=status.HTTP_204_NO_CONTENT)


class TypeListView(SchoolViewMixin, APIView):
    permission_required = {"GET": VIEW, "POST": EDIT}

    @extend_schema(tags=TAG, summary="Incident types")
    def get(self, request):
        manages = services.manages(self.account)
        return Response({"results": [s.type_data(t) for t in services.types(include_off=manages)]})

    @extend_schema(tags=TAG, summary="Add an incident type", request=s.TypeSerializer)
    def post(self, request):
        values = _query(s.TypeSerializer, request.data)
        kind = services.save_type(values, account=self.account, request=request._request)
        return Response(s.type_data(kind), status=status.HTTP_201_CREATED)


class TypeDetailView(SchoolViewMixin, APIView):
    permission_required = EDIT

    def _kind(self, type_id) -> IncidentType:
        found = IncidentType.objects.filter(public_id=type_id).first()
        if found is None:
            raise NotFoundError("We couldn’t find that type.")
        return found

    @extend_schema(tags=TAG, summary="Change an incident type", request=s.TypeSerializer)
    def patch(self, request, type_id):
        values = _query(s.TypeSerializer, request.data)
        kind = services.save_type(
            values, kind=self._kind(type_id), account=self.account, request=request._request
        )
        return Response(s.type_data(kind))

    @extend_schema(tags=TAG, summary="Delete (or switch off, when used) an incident type")
    def delete(self, request, type_id):
        outcome = services.delete_type(
            self._kind(type_id), account=self.account, request=request._request
        )
        return Response({"outcome": outcome})

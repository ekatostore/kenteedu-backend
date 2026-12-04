"""Transport API (school addresses; the optional Transport module)."""

from django.db.models import Q
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access.authentication import SchoolViewMixin
from apps.campuses.services import limit_students
from apps.core.errors import NotFoundError
from apps.core.pagination import PagePagination
from apps.people.services.scope import students_for
from apps.people.services.students import current_classes

from . import serializers as s
from . import services
from .models import Boarding, BoardingRegister, Rider, Route, Vehicle

TAG = ["Transport"]
VIEW, CREATE, EDIT, DELETE = (
    ("transport", "view"),
    ("transport", "create"),
    ("transport", "edit"),
    ("transport", "delete"),
)


def _query(serializer_class, data, *, partial=False):
    found = serializer_class(data=data, partial=partial)
    found.is_valid(raise_exception=True)
    return found.validated_data


def _route(view, route_id) -> Route:
    found = services.visible_routes(view.account).filter(public_id=route_id).first()
    if found is None:
        raise NotFoundError("We couldn’t find that route.")
    return found


def _riders(riders) -> list[dict]:
    riders = list(riders)
    classes = current_classes(r.student_id for r in riders)
    return [s.rider_data(r, classes=classes) for r in riders]


class OverviewView(SchoolViewMixin, APIView):
    permission_required = VIEW

    @extend_schema(tags=TAG, summary="Routes, vehicles and what you may do")
    def get(self, request):
        manages = services.manages(self.account)
        routes = list(services.visible_routes(self.account).order_by("name"))
        counts = services.rider_counts(routes)
        crew = set(services.crew_routes(self.account).values_list("pk", flat=True))
        return Response(
            {
                "manages": manages,
                "summary": services.summary(self.account) if manages else None,
                "routes": [
                    {**s.route_data(r, riders=counts.get(r.pk, 0)), "crew": r.pk in crew}
                    for r in routes
                ],
                "vehicles": [s.vehicle_data(v) for v in Vehicle.objects.all()] if manages else [],
                "staff": [s.person(p) for p in services.crew_staff()] if manages else [],
            }
        )


class VehicleListView(SchoolViewMixin, APIView):
    permission_required = CREATE

    @extend_schema(tags=TAG, summary="Add a vehicle", request=s.VehicleSerializer)
    def post(self, request):
        values = _query(s.VehicleSerializer, request.data)
        vehicle = services.save_vehicle(values, account=self.account, request=request._request)
        return Response(s.vehicle_data(vehicle), status=status.HTTP_201_CREATED)


class VehicleDetailView(SchoolViewMixin, APIView):
    permission_required = {"PATCH": EDIT, "DELETE": DELETE}

    def _vehicle(self, vehicle_id) -> Vehicle:
        found = Vehicle.objects.filter(public_id=vehicle_id).first()
        if found is None:
            raise NotFoundError("We couldn’t find that vehicle.")
        return found

    @extend_schema(tags=TAG, summary="Change a vehicle", request=s.VehicleSerializer)
    def patch(self, request, vehicle_id):
        values = _query(s.VehicleSerializer, request.data, partial=True)
        vehicle = services.save_vehicle(
            values,
            vehicle=self._vehicle(vehicle_id),
            account=self.account,
            request=request._request,
        )
        return Response(s.vehicle_data(vehicle))

    @extend_schema(tags=TAG, summary="Delete a vehicle")
    def delete(self, request, vehicle_id):
        services.delete_vehicle(
            self._vehicle(vehicle_id), account=self.account, request=request._request
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class RouteListView(SchoolViewMixin, APIView):
    permission_required = CREATE

    @extend_schema(tags=TAG, summary="Add a route", request=s.RouteSerializer)
    def post(self, request):
        values = _query(s.RouteSerializer, request.data)
        route = services.save_route(values, account=self.account, request=request._request)
        return Response(s.route_data(route, riders=0, stops=True), status=status.HTTP_201_CREATED)


class RouteDetailView(SchoolViewMixin, APIView):
    permission_required = {"GET": VIEW, "PATCH": EDIT, "DELETE": DELETE}

    @extend_schema(tags=TAG, summary="A route: stops and riders")
    def get(self, request, route_id):
        route = _route(self, route_id)
        riders = (
            services.open_riders().filter(route=route).select_related("student", "stop", "route")
        )
        if self.account.role.data_scope in {"own_children", "self"}:
            riders = riders.filter(student__in=students_for(self.account))
        elif not services.on_crew(self.account, route):
            # Multi-Campus (G4): the office sees its campuses' riders; the crew sees the bus.
            riders = limit_students(self.account, riders, "student")
        rows = _riders(riders)
        return Response(
            {
                **s.route_data(route, riders=len(rows), stops=True),
                "rider_list": rows,
                "crew": services.on_crew(self.account, route),
            }
        )

    @extend_schema(tags=TAG, summary="Change a route (and its stops)", request=s.RouteSerializer)
    def patch(self, request, route_id):
        route = _route(self, route_id)
        values = _query(s.RouteSerializer, request.data, partial=True)
        services.save_route(values, route=route, account=self.account, request=request._request)
        route.refresh_from_db()
        return Response(s.route_data(route, stops=True))

    @extend_schema(tags=TAG, summary="Delete a route without riders")
    def delete(self, request, route_id):
        services.delete_route(
            _route(self, route_id), account=self.account, request=request._request
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class RiderListView(SchoolViewMixin, APIView):
    permission_required = {"GET": VIEW, "POST": CREATE}

    @extend_schema(
        tags=TAG,
        summary="Riders",
        parameters=[
            OpenApiParameter("route"),
            OpenApiParameter("student"),
            OpenApiParameter("q"),
            OpenApiParameter("page"),
        ],
    )
    def get(self, request):
        params = request.query_params
        riders = Rider.objects.select_related("student", "route", "stop")
        if params.get("student"):
            riders = riders.filter(student__public_id=params["student"])
        else:
            riders = services.open_riders().select_related("student", "route", "stop")
        if not services.manages(self.account):
            visible = services.visible_routes(self.account)
            riders = riders.filter(route__in=visible)
            if self.account.role.data_scope in {"own_children", "self"}:
                riders = riders.filter(student__in=students_for(self.account))
        else:
            riders = limit_students(self.account, riders, "student")  # Multi-Campus (G4)
        if params.get("route"):
            riders = riders.filter(route__public_id=params["route"])
        if params.get("q"):
            for word in params["q"].split()[:4]:
                riders = riders.filter(
                    Q(student__first_name__icontains=word)
                    | Q(student__middle_name__icontains=word)
                    | Q(student__last_name__icontains=word)
                    | Q(student__admission_number__icontains=word)
                )
        paginator = PagePagination()
        page = paginator.paginate_queryset(
            riders.order_by("route__name", "student__last_name"), request, view=self
        )
        return paginator.get_paginated_response(_riders(page))

    @extend_schema(tags=TAG, summary="Put a student on a route", request=s.RiderInputSerializer)
    def post(self, request):
        values = dict(_query(s.RiderInputSerializer, request.data))
        rider = services.add_rider(
            self.account,
            values.pop("student"),
            values.pop("route"),
            values,
            request=request._request,
        )
        return Response(_riders([rider])[0], status=status.HTTP_201_CREATED)


class RiderDetailView(SchoolViewMixin, APIView):
    permission_required = EDIT

    def _rider(self, rider_id) -> Rider:
        found = (
            Rider.objects.select_related("student", "route__vehicle", "stop")
            .filter(public_id=rider_id)
            .first()
        )
        if found is None:
            raise NotFoundError("We couldn’t find that rider.")
        return found

    @extend_schema(
        tags=TAG,
        summary="Change a rider's stop, direction or route",
        request=s.RiderUpdateSerializer,
    )
    def patch(self, request, rider_id):
        values = _query(s.RiderUpdateSerializer, request.data)
        rider = services.change_rider(
            self.account, self._rider(rider_id), values, request=request._request
        )
        return Response(_riders([rider])[0])

    @extend_schema(tags=TAG, summary="Take a rider off the bus", request=s.EndRideSerializer)
    def delete(self, request, rider_id):
        values = _query(s.EndRideSerializer, request.data or {})
        rider = services.end_ride(
            self.account, self._rider(rider_id), on=values.get("on"), request=request._request
        )
        return Response(_riders([rider])[0])


class RegisterView(SchoolViewMixin, APIView):
    """The boarding register: the driver or attendant (or the office) ticks who boarded."""

    permission_required = VIEW

    def _data(self, route, day, trip):
        found = services.register(self.account, route, day, trip)
        sheet = found["register"]
        classes = current_classes(r.student_id for r in found["riders"])
        return {
            "route": s.route_data(route),
            "date": day,
            "trip": trip,
            "submitted_at": sheet.submitted_at if sheet else None,
            "riders": [
                {
                    **s.rider_data(r, classes=classes),
                    "boarded": found["marks"].get(r.student_id),
                }
                for r in found["riders"]
            ],
        }

    @extend_schema(
        tags=TAG,
        summary="A trip's boarding register",
        parameters=[OpenApiParameter("date"), OpenApiParameter("trip", required=True)],
    )
    def get(self, request, route_id):
        values = _query(s.RegisterQuerySerializer, request.query_params)
        route = _route(self, route_id)
        return Response(
            self._data(route, values.get("date") or timezone.localdate(), values["trip"])
        )

    @extend_schema(
        tags=TAG, summary="Save (or submit) the register", request=s.RegisterInputSerializer
    )
    def put(self, request, route_id):
        values = _query(s.RegisterInputSerializer, request.data)
        route = _route(self, route_id)
        day = values.get("date") or timezone.localdate()
        services.save_register(
            self.account,
            route,
            day,
            values["trip"],
            {m["student"].pk: m["boarded"] for m in values["marks"]},
            submit=values["submit"],
            school=self.school,
        )
        return Response(self._data(route, day, values["trip"]))


class FamilyView(SchoolViewMixin, APIView):
    """Parents and students: each child's ride and today's boarding."""

    permission_required = VIEW

    @extend_schema(tags=TAG, summary="My children's rides")
    def get(self, request):
        today = timezone.localdate()
        students = students_for(self.account)
        rides = (
            services.open_riders()
            .filter(student__in=students)
            .select_related(
                "student", "route__vehicle", "route__driver", "route__attendant", "stop"
            )
        )
        marks = {
            (m.student_id, m.register.trip): m.boarded
            for m in Boarding.objects.select_related("register").filter(
                register__date=today, student__in=students, register__submitted_at__isnull=False
            )
        }
        classes = current_classes(r.student_id for r in rides)
        return Response(
            {
                "results": [
                    {
                        **s.rider_data(r, classes=classes),
                        "route_detail": s.route_data(r.route),
                        "today": {
                            trip: marks.get((r.student_id, trip))
                            for trip in BoardingRegister.Trip.values
                        },
                    }
                    for r in rides
                ]
            }
        )

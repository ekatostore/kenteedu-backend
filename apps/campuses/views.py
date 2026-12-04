"""Campuses API (school addresses; the optional Multi-Campus module): Settings → Campuses,
moving classes between campuses, and which campuses each sign-in may see."""

from django.db.models import Count, Q
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access.authentication import SchoolViewMixin
from apps.access.models import SchoolAccount
from apps.core.errors import NotFoundError

from . import serializers as s
from . import services
from .models import Campus

TAG = ["Campuses"]


def _query(serializer_class, data, *, partial=False):
    found = serializer_class(data=data, partial=partial)
    found.is_valid(raise_exception=True)
    return found.validated_data


def _main_office(view) -> None:
    if services.allowed(view.account) is not None:
        raise PermissionDenied(
            "Campuses are kept by the main office (people who see every campus).",
            code="permission_denied",
        )


def _campus(campus_id) -> Campus:
    found = Campus.objects.filter(public_id=campus_id).first()
    if found is None:
        raise NotFoundError("We couldn’t find that campus.")
    return found


def _rows(account) -> list[dict]:
    mine = services.allowed(account)
    found = Campus.objects.annotate(n=Count("classes", filter=Q(classes__deleted_at__isnull=True)))
    if mine is not None:
        found = found.filter(pk__in=mine)
    return [
        s.campus_data(c, classes=c.n, students=services.students_in([c.pk]).count()) for c in found
    ]


class CampusListView(SchoolViewMixin, APIView):
    permission_required = {"GET": None, "POST": ("settings", "edit")}

    @extend_schema(tags=TAG, summary="The school's campuses")
    def get(self, request):
        return Response(
            {
                "on": services.on(),
                "manages": services.allowed(self.account) is None
                and "edit" in self.account.permission_map().get("settings", []),
                "results": _rows(self.account),
                "unassigned_classes": _unassigned(),
            }
        )

    @extend_schema(tags=TAG, summary="Add a campus", request=s.CampusSerializer)
    def post(self, request):
        _main_office(self)
        values = _query(s.CampusSerializer, request.data)
        campus = services.save(self.account, values, request=request._request)
        return Response(s.campus_data(campus), status=status.HTTP_201_CREATED)


def _unassigned() -> list[dict]:
    from apps.academics.models import SchoolClass

    return [
        {"id": str(c.public_id), "name": c.name}
        for c in SchoolClass.objects.select_related("level").filter(campus__isnull=True)
    ]


class CampusDetailView(SchoolViewMixin, APIView):
    permission_required = ("settings", "edit")

    @extend_schema(tags=TAG, summary="Change a campus", request=s.CampusSerializer)
    def patch(self, request, campus_id):
        _main_office(self)
        values = _query(s.CampusSerializer, request.data, partial=True)
        campus = services.save(
            self.account, values, campus=_campus(campus_id), request=request._request
        )
        return Response(s.campus_data(campus))

    @extend_schema(tags=TAG, summary="Delete a campus with no classes")
    def delete(self, request, campus_id):
        _main_office(self)
        services.delete(self.account, _campus(campus_id), request=request._request)
        return Response(status=status.HTTP_204_NO_CONTENT)


class CampusClassesView(SchoolViewMixin, APIView):
    permission_required = ("classes", "edit")

    @extend_schema(tags=TAG, summary="Move classes to this campus", request=s.MoveClassesSerializer)
    def put(self, request, campus_id):
        _main_office(self)
        values = _query(s.MoveClassesSerializer, request.data)
        moved = services.move_classes(
            self.account, _campus(campus_id), values["classes"], request=request._request
        )
        return Response({"moved": moved})


def _person(account: SchoolAccount) -> dict:
    return {
        "id": str(account.public_id),
        "full_name": account.user.full_name,
        "role": account.role.name,
        "status": account.status,
        "campuses": [{"id": str(c.public_id), "name": c.name} for c in account.campuses.all()],
        "fixed": account.role.is_system,
    }


class AccessListView(SchoolViewMixin, APIView):
    permission_required = ("users", "view")

    @extend_schema(tags=TAG, summary="Which campuses each staff sign-in sees")
    def get(self, request):
        _main_office(self)
        found = (
            SchoolAccount.objects.select_related("user", "role")
            .prefetch_related("campuses")
            .filter(role__kind="staff")
            .exclude(status=SchoolAccount.Status.SUSPENDED)
            .order_by("user__full_name")
        )
        return Response({"results": [_person(a) for a in found]})


class AccessDetailView(SchoolViewMixin, APIView):
    permission_required = ("users", "edit")

    @extend_schema(
        tags=TAG,
        summary="Limit a sign-in to campuses (none: the whole school)",
        request=s.AccessSerializer,
    )
    def put(self, request, account_id):
        _main_office(self)
        person = (
            SchoolAccount.objects.select_related("user", "role")
            .filter(public_id=account_id, role__kind="staff")
            .first()
        )
        if person is None:
            raise NotFoundError("We couldn’t find that person.")
        values = _query(s.AccessSerializer, request.data)
        services.set_access(self.account, person, values["campuses"], request=request._request)
        return Response(_person(person))

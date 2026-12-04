"""Inventory API (school addresses; the optional Inventory module)."""

from django.db.models import F, Q
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access.authentication import SchoolViewMixin
from apps.campuses.services import limit_people
from apps.core.errors import ApiError, NotFoundError
from apps.core.pagination import PagePagination

from . import serializers as s
from . import services
from .models import Asset, Item, Movement, StockRequest

TAG = ["Inventory"]
VIEW, CREATE, EDIT, DELETE = (
    ("inventory", "view"),
    ("inventory", "create"),
    ("inventory", "edit"),
    ("inventory", "delete"),
)


def _query(serializer_class, data, *, partial=False):
    found = serializer_class(data=data, partial=partial)
    found.is_valid(raise_exception=True)
    return found.validated_data


def _page(view, request, rows, build):
    paginator = PagePagination()
    page = paginator.paginate_queryset(rows, request, view=view)
    return paginator.get_paginated_response([build(r) for r in page])


def _words(rows, q: str, *fields):
    for word in (q or "").split()[:4]:
        match = Q()
        for field in fields:
            match |= Q(**{f"{field}__icontains": word})
        rows = rows.filter(match)
    return rows


class OverviewView(SchoolViewMixin, APIView):
    permission_required = VIEW

    @extend_schema(tags=TAG, summary="The store: figures and what you may do")
    def get(self, request):
        manages = services.manages(self.account)
        return Response(
            {
                "manages": manages,
                "can_request": services.can_request(self.account),
                "summary": services.summary(self.account) if manages else None,
                "categories": services.categories(),
                "staff": [s.person(p) for p in services.staff_choices()] if manages else [],
                "next_tag": services.next_tag() if manages else "",
            }
        )


class ItemListView(SchoolViewMixin, APIView):
    permission_required = {"GET": VIEW, "POST": CREATE}

    @extend_schema(
        tags=TAG,
        summary="Stock items",
        parameters=[
            OpenApiParameter("q"),
            OpenApiParameter("category"),
            OpenApiParameter("low"),
            OpenApiParameter("inactive"),
            OpenApiParameter("page"),
        ],
    )
    def get(self, request):
        params = request.query_params
        rows = Item.objects.all()
        if not (params.get("inactive") == "1" and services.manages(self.account)):
            rows = rows.filter(active=True)
        if params.get("category"):
            rows = rows.filter(category=params["category"])
        if params.get("low") == "1":
            rows = rows.filter(reorder_level__gt=0, quantity__lte=F("reorder_level"))
        rows = _words(rows, params.get("q", ""), "name", "code", "category", "location")
        return _page(self, request, rows.order_by("name"), s.item_data)

    @extend_schema(tags=TAG, summary="Add a stock item", request=s.ItemSerializer)
    def post(self, request):
        values = _query(s.ItemSerializer, request.data)
        item = services.save_item(values, account=self.account, request=request._request)
        return Response(s.item_data(item), status=status.HTTP_201_CREATED)


def _item(item_id) -> Item:
    found = Item.objects.filter(public_id=item_id).first()
    if found is None:
        raise NotFoundError("We couldn’t find that item.")
    return found


class ItemDetailView(SchoolViewMixin, APIView):
    permission_required = {"GET": VIEW, "PATCH": EDIT, "DELETE": DELETE}

    @extend_schema(tags=TAG, summary="A stock item (the storekeeper sees its movements)")
    def get(self, request, item_id):
        item = _item(item_id)
        data = s.item_data(item)
        if services.manages(self.account):
            movements = item.movements.select_related("item", "student", "staff", "by")[:30]
            data["movements"] = [s.movement_data(m) for m in movements]
        return Response(data)

    @extend_schema(tags=TAG, summary="Change a stock item", request=s.ItemSerializer)
    def patch(self, request, item_id):
        values = _query(s.ItemSerializer, request.data, partial=True)
        values.pop("opening", None)
        item = services.save_item(
            values, item=_item(item_id), account=self.account, request=request._request
        )
        return Response(s.item_data(item))

    @extend_schema(tags=TAG, summary="Delete an item that never moved")
    def delete(self, request, item_id):
        services.delete_item(_item(item_id), account=self.account, request=request._request)
        return Response(status=status.HTTP_204_NO_CONTENT)


class MoveView(SchoolViewMixin, APIView):
    permission_required = EDIT

    @extend_schema(
        tags=TAG,
        summary="Receive, issue, take back, count or write off stock",
        request=s.MoveSerializer,
    )
    def post(self, request, item_id, kind):
        if kind not in s.MOVE_KINDS:
            raise ApiError("Unknown kind of movement.", code="invalid")
        values = _query(s.MoveSerializer, request.data)
        movement = services.move(
            self.account,
            _item(item_id),
            kind,
            values,
            school=self.school,
            request=request._request,
        )
        movement.refresh_from_db()
        return Response(s.movement_data(movement), status=status.HTTP_201_CREATED)


class MovementListView(SchoolViewMixin, APIView):
    permission_required = VIEW

    @extend_schema(
        tags=TAG,
        summary="Stock movements (the storekeeper)",
        parameters=[
            OpenApiParameter("item"),
            OpenApiParameter("kind"),
            OpenApiParameter("student"),
            OpenApiParameter("staff"),
            OpenApiParameter("q"),
            OpenApiParameter("page"),
        ],
    )
    def get(self, request):
        params = request.query_params
        rows = Movement.objects.select_related("item", "student", "staff", "by")
        if not services.manages(self.account):
            # Others see what was handed to them, and staff who can see a student's profile
            # see what the student was given (the profile's Items tab).
            from apps.people.services.scope import students_for

            mine = Q(staff__account=self.account)
            if params.get("student"):
                mine |= Q(student__in=students_for(self.account))
            rows = rows.filter(mine)
        else:
            # Multi-Campus (G4): what went to their campuses' students and staff (and stock
            # received or counted, which is about nobody).
            rows = limit_people(self.account, rows)
        for key, field in (
            ("item", "item__public_id"),
            ("student", "student__public_id"),
            ("staff", "staff__public_id"),
        ):
            if params.get(key):
                rows = rows.filter(**{field: params[key]})
        if params.get("kind") in s.MOVE_KINDS:
            rows = rows.filter(kind=params["kind"])
        rows = _words(
            rows,
            params.get("q", ""),
            "item__name",
            "student__first_name",
            "student__last_name",
            "staff__first_name",
            "staff__last_name",
            "other",
            "supplier",
            "reference",
        )
        return _page(self, request, rows.order_by("-date", "-id"), s.movement_data)


class ChargeView(SchoolViewMixin, APIView):
    permission_required = EDIT

    @extend_schema(tags=TAG, summary="Put a kept charge on the student's invoice", request=None)
    def post(self, request, movement_id):
        movement = (
            Movement.objects.select_related("item", "student").filter(public_id=movement_id).first()
        )
        if movement is None:
            raise NotFoundError("We couldn’t find that issue.")
        services.charge_now(self.account, movement, school=self.school)
        return Response(s.movement_data(movement))


class RequestListView(SchoolViewMixin, APIView):
    permission_required = {"GET": VIEW, "POST": CREATE}

    @extend_schema(
        tags=TAG,
        summary="Store requests (yours; the storekeeper sees everyone's)",
        parameters=[OpenApiParameter("status"), OpenApiParameter("page")],
    )
    def get(self, request):
        rows = services.visible_requests(self.account)
        wanted = request.query_params.get("status")
        if wanted in StockRequest.Status.values:
            rows = rows.filter(status=wanted)
        return _page(self, request, rows.order_by("-created_at"), s.request_data)

    @extend_schema(tags=TAG, summary="Ask the store for items", request=s.RequestInputSerializer)
    def post(self, request):
        values = _query(s.RequestInputSerializer, request.data)
        found = services.create_request(
            self.account, values, school=self.school, request=request._request
        )
        return Response(s.request_data(found), status=status.HTTP_201_CREATED)


class RequestActionView(SchoolViewMixin, APIView):
    """issue and decline (the storekeeper), cancel (the person who asked)."""

    permission_required = VIEW

    @extend_schema(
        tags=TAG, summary="Issue, decline or cancel a request", request=s.IssueSerializer
    )
    def post(self, request, request_id, action):
        found = services.visible_requests(self.account).filter(public_id=request_id).first()
        if found is None:
            raise NotFoundError("We couldn’t find that request.")
        if action == "issue":
            values = _query(s.IssueSerializer, request.data)
            found = services.issue_request(
                self.account,
                found,
                {line["line"]: line["quantity"] for line in values["lines"]},
                note=values.get("note", ""),
                school=self.school,
                request=request._request,
            )
        elif action == "decline":
            values = _query(s.DeclineSerializer, request.data)
            found = services.decline_request(
                self.account,
                found,
                note=values.get("note", ""),
                school=self.school,
                request=request._request,
            )
        elif action == "cancel":
            found = services.cancel_request(self.account, found, request=request._request)
        else:
            raise ApiError("Unknown action.", code="invalid")
        return Response(s.request_data(found))


class AssetListView(SchoolViewMixin, APIView):
    permission_required = {"GET": VIEW, "POST": CREATE}

    @extend_schema(
        tags=TAG,
        summary="The asset register (others: the assets in their care)",
        parameters=[
            OpenApiParameter("q"),
            OpenApiParameter("category"),
            OpenApiParameter("status"),
            OpenApiParameter("attention"),
            OpenApiParameter("custodian"),
            OpenApiParameter("mine"),
            OpenApiParameter("page"),
        ],
    )
    def get(self, request):
        params = request.query_params
        rows = services.visible_assets(self.account)
        wanted = params.get("status")
        if wanted in Asset.Status.values:
            rows = rows.filter(status=wanted)
        elif wanted != "all":
            rows = rows.exclude(status=Asset.Status.DISPOSED)
        if params.get("attention") == "1":
            rows = rows.filter(
                Q(condition__in=services.ATTENTION)
                | Q(status__in=[Asset.Status.REPAIR, Asset.Status.MISSING])
            )
        if params.get("category"):
            rows = rows.filter(category=params["category"])
        if params.get("custodian"):
            rows = rows.filter(custodian__public_id=params["custodian"])
        if params.get("mine") == "1":
            rows = rows.filter(custodian__account=self.account)
        rows = _words(
            rows,
            params.get("q", ""),
            "tag",
            "name",
            "serial_number",
            "location",
            "custodian__first_name",
            "custodian__last_name",
        )
        return _page(self, request, rows.order_by("tag"), s.asset_data)

    @extend_schema(tags=TAG, summary="Add an asset", request=s.AssetSerializer)
    def post(self, request):
        values = _query(s.AssetSerializer, request.data)
        asset = services.save_asset(values, account=self.account, request=request._request)
        return Response(s.asset_data(asset, logs=True), status=status.HTTP_201_CREATED)


class AssetDetailView(SchoolViewMixin, APIView):
    permission_required = {"GET": VIEW, "PATCH": EDIT, "DELETE": DELETE}

    def _asset(self, asset_id) -> Asset:
        found = services.visible_assets(self.account).filter(public_id=asset_id).first()
        if found is None:
            raise NotFoundError("We couldn’t find that asset.")
        return found

    @extend_schema(tags=TAG, summary="An asset with its history")
    def get(self, request, asset_id):
        return Response(s.asset_data(self._asset(asset_id), logs=True))

    @extend_schema(tags=TAG, summary="Change an asset", request=s.AssetSerializer)
    def patch(self, request, asset_id):
        values = _query(s.AssetSerializer, request.data, partial=True)
        asset = services.save_asset(
            values, asset=self._asset(asset_id), account=self.account, request=request._request
        )
        return Response(s.asset_data(asset, logs=True))

    @extend_schema(tags=TAG, summary="Delete an asset added by mistake")
    def delete(self, request, asset_id):
        services.delete_asset(self._asset(asset_id), account=self.account, request=request._request)
        return Response(status=status.HTTP_204_NO_CONTENT)

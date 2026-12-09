from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access.authentication import SchoolViewMixin
from apps.access.permissions import ADMIN_ROLE_KEYS
from apps.core.errors import ApiError
from apps.core.pagination import PagePagination
from apps.fees.services import online
from apps.tenancy import sender_ids

from .services import integrations
from .services import recycle_bin as bin_

TAGS = ["School · settings"]
SETTINGS_VIEW = ("settings", "view")
SETTINGS_EDIT = ("settings", "edit")
MAX_ITEMS = 200


def _whole_school(view) -> None:
    if view.account.role.data_scope != "all":
        raise PermissionDenied(
            "Only staff who see the whole school can open this.", code="permission_denied"
        )


class ItemsSerializer(serializers.Serializer):
    items = serializers.ListField(
        child=serializers.CharField(max_length=80), min_length=1, max_length=MAX_ITEMS
    )


class RecycleBinView(SchoolViewMixin, APIView):
    permission_required = SETTINGS_VIEW

    @extend_schema(
        tags=TAGS,
        summary="Recycle bin: deleted in the last 30 days, newest first",
        parameters=[
            OpenApiParameter("q", description="Search names"),
            OpenApiParameter("type", enum=list(bin_.KINDS)),
            OpenApiParameter("page", int),
            OpenApiParameter("page_size", int),
        ],
    )
    def get(self, request):
        _whole_school(self)
        kind = request.query_params.get("type") or ""
        if kind and kind not in bin_.KINDS:
            raise ApiError("Unknown type.", code="invalid_filter")
        search = (request.query_params.get("q") or "").strip()
        now = timezone.now()
        found = [item.as_dict(now) for item in bin_.items(search=search, kind=kind)]
        pages = PagePagination()
        response = pages.get_paginated_response(pages.paginate_queryset(found, request, view=self))
        data = response.data
        counts = bin_.counts()
        data["types"] = [
            {"key": k.key, "label": k.label, "count": counts.get(k.key, 0)}
            for k in bin_.KINDS.values()
        ]
        data["keep_days"] = bin_.KEEP_DAYS
        return response


class RecycleBinRestoreView(SchoolViewMixin, APIView):
    permission_required = SETTINGS_EDIT

    @extend_schema(tags=TAGS, summary="Restore items", request=ItemsSerializer)
    def post(self, request):
        _whole_school(self)
        data = ItemsSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        outcome = bin_.restore(
            data.validated_data["items"], by=request.user, request=request._request
        )
        return Response(outcome.as_dict("restored"))


class RecycleBinPurgeView(SchoolViewMixin, APIView):
    permission_required = SETTINGS_EDIT

    @extend_schema(tags=TAGS, summary="Delete items for good", request=ItemsSerializer)
    def post(self, request):
        _whole_school(self)
        data = ItemsSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        outcome = bin_.purge(
            data.validated_data["items"], by=request.user, request=request._request
        )
        return Response(outcome.as_dict("deleted"))


class IntegrationsView(SchoolViewMixin, APIView):
    permission_required = SETTINGS_VIEW

    @extend_schema(tags=TAGS, summary="Integrations: SMS, email, payments and sign-in")
    def get(self, request):
        return Response(integrations.status(self.school, self.account))


class TestSmsSerializer(serializers.Serializer):
    phone = serializers.CharField(max_length=20, required=False, allow_blank=True, default="")


class TestSmsView(SchoolViewMixin, APIView):
    permission_required = SETTINGS_EDIT

    @extend_schema(
        tags=TAGS, summary="Send a test SMS (to you, or a number)", request=TestSmsSerializer
    )
    def post(self, request):
        data = TestSmsSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        number = integrations.send_test_sms(
            self.school, self.account, data.validated_data["phone"], request=request._request
        )
        return Response({"sent_to": number}, status=202)


class SettlementSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(list(online.KINDS))
    bank_code = serializers.CharField(max_length=20)
    account_number = serializers.CharField(max_length=30)
    business_name = serializers.CharField(max_length=120, required=False, allow_blank=True)
    password = serializers.CharField(max_length=128, trim_whitespace=False)


def _admin(view, what: str = "change where payments go") -> None:
    if view.account.role.key not in ADMIN_ROLE_KEYS:
        raise PermissionDenied(f"Only a School Admin can {what}.", code="permission_denied")


def _settlement(found) -> dict:
    return {"enabled": found.enabled, "settlement": online.status_of(found)}


class OnlinePaymentsView(SchoolViewMixin, APIView):
    permission_required = SETTINGS_EDIT

    @extend_schema(
        tags=TAGS,
        summary="Set or change the account parents' online payments settle to",
        request=SettlementSerializer,
        description="Needs a School Admin and their password. Creates (or changes) the "
        "school's Paystack subaccount.",
    )
    def put(self, request):
        _admin(self)
        data = SettlementSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        if not request.user.check_password(data.validated_data["password"]):
            raise ApiError(
                "That password isn’t right.",
                code="invalid",
                extra={"password": ["That password isn’t right."]},
            )
        found = online.save_settlement(
            self.school, data.validated_data, account=self.account, request=request._request
        )
        return Response(_settlement(found))

    @extend_schema(tags=TAGS, summary="Stop parents paying online")
    def delete(self, request):
        _admin(self)
        found = online.turn_off(self.school, account=self.account, request=request._request)
        return Response(_settlement(found))


class PaymentBanksView(SchoolViewMixin, APIView):
    permission_required = SETTINGS_EDIT

    @extend_schema(
        tags=TAGS,
        summary="Mobile Money networks or banks to settle to",
        parameters=[OpenApiParameter("type", enum=list(online.KINDS))],
    )
    def get(self, request):
        return Response({"results": online.banks(request.query_params.get("type") or "")})


SENDER_ID_ADMIN = "change the school’s SMS sender ID"


class SenderIdSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=40)
    purpose = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")


class SmsSenderView(SchoolViewMixin, APIView):
    permission_required = {"GET": SETTINGS_VIEW, "POST": SETTINGS_EDIT}

    @extend_schema(tags=TAGS, summary="The school's SMS sender ID")
    def get(self, request):
        return Response(sender_ids.overview(self.school))

    @extend_schema(
        tags=TAGS,
        summary="Ask for the school's own SMS sender ID",
        request=SenderIdSerializer,
        description="School Admins only. The platform team registers it with the SMS provider "
        "and approves it; until then SMS go out under the platform's name.",
    )
    def post(self, request):
        _admin(self, SENDER_ID_ADMIN)
        data = SenderIdSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        sender_ids.ask(
            self.school,
            self.account,
            name=data.validated_data["name"],
            purpose=data.validated_data["purpose"],
            request=request._request,
        )
        return Response(sender_ids.overview(self.school), status=201)


class SmsSenderRequestView(SchoolViewMixin, APIView):
    permission_required = SETTINGS_EDIT

    @extend_schema(tags=TAGS, summary="Withdraw the sender ID request that's waiting")
    def delete(self, request):
        _admin(self, SENDER_ID_ADMIN)
        sender_ids.withdraw(self.school, self.account, request=request._request)
        return Response(sender_ids.overview(self.school))


class SmsSenderCurrentView(SchoolViewMixin, APIView):
    permission_required = SETTINGS_EDIT

    @extend_schema(tags=TAGS, summary="Stop using the school's own sender ID")
    def delete(self, request):
        _admin(self, SENDER_ID_ADMIN)
        sender_ids.stop_using(self.school, self.account, request=request._request)
        return Response(sender_ids.overview(self.school))

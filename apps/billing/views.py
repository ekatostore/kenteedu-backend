"""A school's own billing (/api/v1/billing/ on its address): Settings → Subscription (09/07),
Renew or change plan (09/08). These keep working in read-only mode (09/09), so a school can
always renew. Also the Paystack webhook, on the platform's address only."""

import logging

from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access.authentication import SchoolViewMixin
from apps.core.errors import ApiError, NotFoundError

from . import rules
from . import serializers as s
from .models import BillingProfile, Checkout, Invoice
from .pdf import invoice_pdf
from .services import checkout, common, school

logger = logging.getLogger(__name__)
TAGS = ["Billing (school)"]
SETTINGS_VIEW = ("settings", "view")
SETTINGS_EDIT = ("settings", "edit")


def _school(route):
    """The platform's School record for this request. self.school is a lightweight
    SchoolRoute, which can't be used in queries on billing's foreign keys."""
    from apps.tenancy.models import School

    return School.objects.select_related("subscription").get(pk=route.pk)


def _who(account) -> str:
    return f"{account.user.full_name} ({account.role.name})"


class BillingView(SchoolViewMixin, APIView):
    permission_required = SETTINGS_VIEW

    @extend_schema(tags=TAGS, summary="Settings → Subscription (09/07)")
    def get(self, request):
        return Response(s.plain(school.page(_school(self.school))))


class QuoteView(SchoolViewMixin, APIView):
    permission_required = SETTINGS_VIEW

    @extend_schema(
        tags=TAGS,
        summary="Order summary for a plan (09/08)",
        parameters=[
            OpenApiParameter("plan", required=True),
            OpenApiParameter("students", type=int),
        ],
    )
    def get(self, request):
        data = s.QuoteSerializer(data=request.query_params)
        data.is_valid(raise_exception=True)
        values = data.validated_data
        return Response(
            s.plain(
                checkout.quote(
                    _school(self.school), plan_code=values["plan"], students=values.get("students")
                )
            )
        )


class CheckoutView(SchoolViewMixin, APIView):
    permission_required = SETTINGS_EDIT

    @extend_schema(
        tags=TAGS,
        summary="Pay: Mobile Money or card (Paystack), or bank transfer",
        request=s.CheckoutSerializer,
    )
    def post(self, request):
        data = s.CheckoutSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        values = data.validated_data
        result = checkout.start(
            _school(self.school),
            plan_code=values["plan"],
            students=values["students"],
            method=values["method"],
            network=values["network"],
            phone=values["phone"],
            account=self.account,
        )
        common.audit(
            "billing.checkout_started",
            target=None,
            actor_label=_who(self.account),
            summary=f"{self.school.name} · {result['invoice']} · "
            f"{rules.CHECKOUT_METHODS[values['method']]} · {rules.cedis(result['amount'])}",
        )
        return Response(s.plain(result), status=status.HTTP_201_CREATED)


class CheckoutVerifyView(SchoolViewMixin, APIView):
    permission_required = SETTINGS_VIEW

    @extend_schema(tags=TAGS, summary="After Paystack: has the payment gone through?")
    def post(self, request, reference):
        result = checkout.confirm(reference, school=self.school)
        return Response(_checkout_body(result))


def _checkout_body(found: Checkout) -> dict:
    invoice = found.payment.invoice if found.payment_id else found.invoice
    return {
        "reference": found.reference,
        "status": found.status,
        "status_label": found.get_status_display(),
        "amount": s.money(found.amount),
        "invoice": invoice.number,
        "receipt_number": found.payment.receipt_number if found.payment_id else None,
        "message": found.gateway_response,
    }


class SwitchPlanView(SchoolViewMixin, APIView):
    permission_required = SETTINGS_EDIT

    @extend_schema(
        tags=TAGS,
        summary="Switch plan at renewal (or cancel the switch)",
        request=s.SwitchPlanSerializer,
    )
    def post(self, request):
        from apps.tenancy.models import Plan

        data = s.SwitchPlanSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        sub = checkout.subscription_for(_school(self.school))
        code = data.validated_data["plan"]
        plan = Plan.objects.filter(code=code, is_active=True).first() if code else None
        if code and plan is None:
            raise ApiError(
                "Choose one of the plans on offer.",
                code="invalid",
                extra={"plan": ["Choose one of the plans on offer."]},
            )
        checkout.switch_at_renewal(sub, plan, by_label=_who(self.account))
        common.audit(
            "billing.plan_switch",
            target=sub.school,
            actor_label=_who(self.account),
            summary=f"At renewal: {sub.renewal_plan.label}",
        )
        return Response(s.plain(school.page(_school(self.school))))


class BillingDetailsView(SchoolViewMixin, APIView):
    permission_required = SETTINGS_EDIT

    @extend_schema(
        tags=TAGS, summary="Edit billing details (09/07)", request=s.BillingDetailsSerializer
    )
    def patch(self, request):
        data = s.BillingDetailsSerializer(data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        details, _ = BillingProfile.objects.get_or_create(school_id=self.school.pk)
        for field, value in data.validated_data.items():
            setattr(details, field, value)
        details.save()
        return Response(s.plain(school.page(_school(self.school))["billing_details"]))


class InvoicePdfView(SchoolViewMixin, APIView):
    permission_required = SETTINGS_VIEW

    @extend_schema(
        tags=TAGS,
        summary="Download one of the school's invoices",
        responses={(200, "application/pdf"): bytes},
    )
    def get(self, request, number):
        invoice = (
            Invoice.objects.select_related("school", "plan")
            .filter(number=number, school_id=self.school.pk)
            .first()
        )
        if invoice is None:
            raise NotFoundError("That invoice doesn’t exist.")
        response = HttpResponse(invoice_pdf(invoice), content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{invoice.number}.pdf"'
        return response


@csrf_exempt
@require_POST
def paystack_webhook(request):
    """POST /api/v1/billing/paystack/webhook/ — set this URL in the Paystack dashboard. It
    answers on the platform's address only, never a school's."""
    if getattr(request, "school", None) is not None:
        return JsonResponse({"code": "not_found", "detail": "Not found."}, status=404)
    code = checkout.handle_webhook(request.body, request.headers.get("x-paystack-signature", ""))
    if code != 200:
        logger.info("Paystack webhook answered %s at %s", code, timezone.now())
    return JsonResponse({"ok": code == 200}, status=code)

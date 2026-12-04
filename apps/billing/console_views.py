"""Console billing (02/07 plans & pricing, 02/08 subscriptions & invoices, 02/14 invoice
detail & record payment). billing.view to look, billing.manage to change."""

from datetime import date, timedelta

from django.http import HttpResponse, StreamingHttpResponse
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.console import roles
from apps.console.authentication import ConsoleViewMixin
from apps.core.csvexport import csv_rows
from apps.core.errors import ApiError, NotFoundError
from apps.core.files import set_download
from apps.core.pagination import PagePagination
from apps.tenancy.models import Plan, School, Subscription

from . import rules
from . import serializers as s
from .models import AddOn, Invoice, Payment, SubscriptionAddOn
from .pdf import invoice_pdf
from .services import checkout, common, extensions, invoicing, payments, plans, reporting

TAGS = ["Console · billing"]
VIEW_OR_MANAGE = {
    "GET": roles.BILLING_VIEW,
    "POST": roles.BILLING_MANAGE,
    "PUT": roles.BILLING_MANAGE,
    "PATCH": roles.BILLING_MANAGE,
    "DELETE": roles.BILLING_MANAGE,
}
EXPORT_LIMIT = 20_000


def _invoice(number: str) -> Invoice:
    invoice = (
        Invoice.objects.select_related("school", "plan", "school__subscription", "replaced_by")
        .filter(number=number)
        .first()
    )
    if invoice is None:
        raise NotFoundError("That invoice doesn’t exist.")
    return invoice


def _school(public_id) -> School:
    school = School.objects.select_related("subscription__plan").filter(public_id=public_id).first()
    if school is None:
        raise NotFoundError("That school doesn’t exist.")
    return school


def _page(view, request, items, build):
    paginator = PagePagination()
    page = paginator.paginate_queryset(items, request, view=view)
    return paginator.get_paginated_response([build(item) for item in page])


# --- plans & pricing (02/07) ------------------------------------------------------------------


class PricingView(ConsoleViewMixin, APIView):
    permission_required = VIEW_OR_MANAGE

    @extend_schema(tags=TAGS, summary="Plans, the after-grace policy and add-ons (02/07)")
    def get(self, request):
        return Response(s.plain(plans.pricing()))

    @extend_schema(tags=TAGS, summary="Save pricing", request=s.PricingSerializer)
    def put(self, request):
        data = s.PricingSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        return Response(
            plans.save_pricing(data.validated_data, by=self.staff.user, request=request)
        )


class PlanCreateView(ConsoleViewMixin, APIView):
    permission_required = roles.BILLING_MANAGE

    @extend_schema(tags=TAGS, summary="New plan", request=s.PlanCreateSerializer)
    def post(self, request):
        data = s.PlanCreateSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        plan = plans.create_plan(data.validated_data, by=self.staff.user, request=request)
        return Response(s.plain(plans.plan_row(plan, schools=0)), status=status.HTTP_201_CREATED)


class AddOnListView(ConsoleViewMixin, APIView):
    permission_required = VIEW_OR_MANAGE

    @extend_schema(tags=TAGS, summary="Add-ons")
    def get(self, request):
        AddOn.ensure_defaults()
        return Response(s.plain([plans.addon_row(a) for a in AddOn.objects.all()]))

    @extend_schema(tags=TAGS, summary="Add an add-on", request=s.AddOnSerializer)
    def post(self, request):
        data = s.AddOnSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        addon = plans.save_addon(data.validated_data, by=self.staff.user, request=request)
        return Response(s.plain(plans.addon_row(addon)), status=status.HTTP_201_CREATED)


class AddOnDetailView(ConsoleViewMixin, APIView):
    permission_required = VIEW_OR_MANAGE

    def _addon(self, addon_id) -> AddOn:
        addon = AddOn.objects.filter(public_id=addon_id).first()
        if addon is None:
            raise NotFoundError("That add-on doesn’t exist.")
        return addon

    @extend_schema(tags=TAGS, summary="Change an add-on", request=s.AddOnSerializer)
    def patch(self, request, addon_id):
        addon = self._addon(addon_id)
        data = s.AddOnSerializer(data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        addon = plans.save_addon(
            data.validated_data, by=self.staff.user, addon=addon, request=request
        )
        return Response(s.plain(plans.addon_row(addon)))

    @extend_schema(tags=TAGS, summary="Delete an add-on no school has")
    def delete(self, request, addon_id):
        plans.delete_addon(self._addon(addon_id), by=self.staff.user, request=request)
        return Response(status=status.HTTP_204_NO_CONTENT)


# --- invoices (02/08, 02/14) ----------------------------------------------------------------------

INVOICE_PARAMETERS = [
    OpenApiParameter("q", description="Invoice number or school"),
    OpenApiParameter("plan", description="Plan code"),
    OpenApiParameter("status", enum=list(rules.INVOICE_STATUSES)),
    OpenApiParameter("school", description="School id"),
]


class InvoiceListView(ConsoleViewMixin, APIView):
    permission_required = VIEW_OR_MANAGE

    @extend_schema(
        tags=TAGS, summary="Invoices, with the four cards (02/08)", parameters=INVOICE_PARAMETERS
    )
    def get(self, request):
        today = timezone.localdate()
        queryset = reporting.invoices(request.query_params, today)
        response = _page(self, request, queryset, lambda i: s.invoice_row(i, today))
        response.data["stats"] = s.plain(reporting.stats(today))
        response.data["plans"] = [{"code": p.code, "label": p.label} for p in Plan.objects.all()]
        response.data["statuses"] = [
            {"code": k, "label": v} for k, v in rules.INVOICE_STATUSES.items()
        ]
        return response

    @extend_schema(tags=TAGS, summary="Create invoice", request=s.CreateInvoiceSerializer)
    def post(self, request):
        data = s.CreateInvoiceSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        values = data.validated_data
        school = _school(values["school"])
        subscription = getattr(school, "subscription", None)
        if values["kind"] == "next_period":
            if subscription is None:
                raise ApiError("This school has no subscription.", code="no_subscription")
            period = invoicing.next_period(subscription)
            if invoicing.open_period_invoice(school, period.starts_on):
                raise ApiError("The next period is already invoiced.", code="already_invoiced")
            invoice = invoicing.issue_period(
                subscription,
                period,
                students=values.get("students"),
                by=self.staff.user,
                send=values["send"],
            )
        else:
            items = [(i["description"], i["quantity"], i["unit_price"]) for i in values["items"]]
            for row in values["addons"]:
                addon = AddOn.objects.filter(public_id=row["addon"]).first()
                if addon is None:
                    raise ApiError(
                        "Choose one of the add-ons.",
                        code="invalid",
                        extra={"addons": ["Unknown add-on."]},
                    )
                items.append((addon.name, row["quantity"], addon.price))
            invoice = invoicing.custom_invoice(
                school,
                items=items,
                due=values["due_on"],
                by=self.staff.user,
                send=values["send"],
            )
        common.audit(
            "billing.invoice_created",
            target=invoice,
            actor=self.staff.user,
            summary=f"{invoice.number} · {school.name} · {rules.cedis(invoice.total)}",
            request=request,
        )
        return Response(
            s.invoice_detail(invoice, timezone.localdate()), status=status.HTTP_201_CREATED
        )


class InvoiceExportView(ConsoleViewMixin, APIView):
    permission_required = roles.BILLING_VIEW

    @extend_schema(
        tags=TAGS,
        summary="Export invoices as CSV",
        parameters=INVOICE_PARAMETERS,
        responses={200: str},
    )
    def get(self, request):
        today = timezone.localdate()
        queryset = reporting.invoices(request.query_params, today)
        total = queryset.count()
        if total > EXPORT_LIMIT:
            raise ApiError(
                f"That's {total:,} invoices. Filter to {EXPORT_LIMIT:,} or fewer.",
                code="export_too_large",
            )
        common.audit(
            "billing.invoices_exported",
            target=None,
            actor=self.staff.user,
            summary=f"Exported {total} invoice{'s' if total != 1 else ''} as CSV",
            request=request,
            metadata={"filters": dict(request.query_params.lists())},
        )
        header = [
            "Invoice",
            "School",
            "Subdomain",
            "Plan",
            "Period",
            "Students",
            "Total (GHS)",
            "Paid (GHS)",
            "Balance (GHS)",
            "Issued",
            "Due",
            "Status",
        ]

        def rows():
            for i in queryset.iterator(chunk_size=500):
                state = reporting.status_of(i, today, reporting.held_for(i))
                yield [
                    i.number,
                    i.school.name,
                    i.school.slug,
                    i.plan.label if i.plan else "",
                    i.period_label,
                    i.students,
                    s.money(i.total),
                    s.money(i.amount_paid),
                    s.money(i.balance),
                    i.issued_on.isoformat(),
                    i.due_on.isoformat(),
                    state["status_label"],
                ]

        response = StreamingHttpResponse(
            csv_rows(header, rows()), content_type="text/csv; charset=utf-8"
        )
        response["Content-Disposition"] = f'attachment; filename="invoices-{today.isoformat()}.csv"'
        return response


class SendRemindersView(ConsoleViewMixin, APIView):
    permission_required = roles.BILLING_MANAGE

    @extend_schema(
        tags=TAGS, summary="Send reminders for unpaid invoices", request=s.SendRemindersSerializer
    )
    def post(self, request):
        data = s.SendRemindersSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        today = timezone.localdate()
        queryset = invoicing.unpaid().select_related("school")
        chosen = data.validated_data.get("invoices")
        if chosen:
            queryset = queryset.filter(number__in=chosen)
        already = queryset.filter(last_reminded_on=today).count()
        sent = 0
        for invoice in list(queryset.exclude(last_reminded_on=today)):
            invoicing.remind(invoice, by=self.staff.user, today=today)
            sent += 1
        common.audit(
            "billing.reminders_sent",
            target=None,
            actor=self.staff.user,
            summary=f"Sent {sent} reminder{'s' if sent != 1 else ''}",
            request=request,
        )
        return Response({"sent": sent, "already_reminded_today": already})


class InvoiceDetailView(ConsoleViewMixin, APIView):
    permission_required = roles.BILLING_VIEW

    @extend_schema(tags=TAGS, summary="Invoice detail (02/14)")
    def get(self, request, number):
        return Response(s.invoice_detail(_invoice(number), timezone.localdate()))


class InvoicePdfView(ConsoleViewMixin, APIView):
    permission_required = roles.BILLING_VIEW

    @extend_schema(
        tags=TAGS, summary="Download the invoice PDF", responses={(200, "application/pdf"): bytes}
    )
    def get(self, request, number):
        invoice = _invoice(number)
        response = HttpResponse(invoice_pdf(invoice), content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{invoice.number}.pdf"'
        return response


class RecordPaymentView(ConsoleViewMixin, APIView):
    permission_required = roles.BILLING_MANAGE
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    @extend_schema(tags=TAGS, summary="Record a payment (02/14)", request=s.RecordPaymentSerializer)
    def post(self, request, number):
        invoice = _invoice(number)
        data = s.RecordPaymentSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        values = data.validated_data
        payment = payments.record(
            invoice,
            amount=values["amount"],
            received_on=values["received_on"],
            method=values["method"],
            network=values["network"],
            reference=values["reference"],
            note=values["note"],
            proof=values.get("proof"),
            by=self.staff.user,
            restore_access=values["restore_access"],
            email_receipt=values["email_receipt"],
            request=request,
        )
        invoice = _invoice(number)
        return Response(
            {
                "payment": s.payment_row(payment),
                "invoice": s.invoice_detail(invoice, timezone.localdate()),
            },
            status=status.HTTP_201_CREATED,
        )


class RemindView(ConsoleViewMixin, APIView):
    permission_required = roles.BILLING_MANAGE

    @extend_schema(tags=TAGS, summary="Send a reminder (SMS & email)")
    def post(self, request, number):
        invoice = invoicing.remind(_invoice(number), by=self.staff.user)
        return Response(s.invoice_detail(invoice, timezone.localdate()))


class VoidView(ConsoleViewMixin, APIView):
    permission_required = roles.BILLING_MANAGE

    @extend_schema(tags=TAGS, summary="Void an invoice", request=s.ReasonSerializer)
    def post(self, request, number):
        data = s.ReasonSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        invoice = invoicing.void(
            _invoice(number),
            reason=data.validated_data["reason"],
            by=self.staff.user,
            request=request,
        )
        return Response(s.invoice_detail(_invoice(invoice.number), timezone.localdate()))


# --- payments ------------------------------------------------------------------------------------


def _payment(payment_id) -> Payment:
    payment = (
        Payment.objects.select_related("invoice__school", "invoice__replaced_by", "recorded_by")
        .filter(public_id=payment_id)
        .first()
    )
    if payment is None:
        raise NotFoundError("That payment doesn’t exist.")
    return payment


class PaymentListView(ConsoleViewMixin, APIView):
    permission_required = roles.BILLING_VIEW

    @extend_schema(
        tags=TAGS,
        summary="Payments tab (02/08)",
        parameters=[
            OpenApiParameter("q"),
            OpenApiParameter("method", enum=list(rules.METHODS)),
            OpenApiParameter("source", enum=list(Payment.Source.values)),
            OpenApiParameter("state", enum=list(Payment.State.values)),
        ],
    )
    def get(self, request):
        params = request.query_params
        queryset = Payment.objects.select_related("invoice__school", "recorded_by").defer("proof")
        search = (params.get("q") or "").strip()
        if search:
            from django.db.models import Q

            queryset = queryset.filter(
                Q(receipt_number__icontains=search)
                | Q(reference__icontains=search)
                | Q(invoice__number__icontains=search)
                | Q(invoice__school__name__icontains=search)
            )
        for field in ("method", "source", "state"):
            if params.get(field):
                queryset = queryset.filter(**{field: params[field]})
        return _page(self, request, queryset.order_by("-received_on", "-created_at"), s.payment_row)


class ReversePaymentView(ConsoleViewMixin, APIView):
    permission_required = roles.BILLING_MANAGE

    @extend_schema(tags=TAGS, summary="Reverse a payment", request=s.ReasonSerializer)
    def post(self, request, payment_id):
        data = s.ReasonSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        payment = payments.reverse(
            _payment(payment_id),
            reason=data.validated_data["reason"],
            by=self.staff.user,
            request=request,
        )
        return Response(s.payment_row(_payment(payment.public_id)))


class PaymentProofView(ConsoleViewMixin, APIView):
    permission_required = roles.BILLING_VIEW

    @extend_schema(tags=TAGS, summary="Download the proof of payment", responses={200: bytes})
    def get(self, request, payment_id):
        payment = _payment(payment_id)
        if not payment.proof_name:
            raise NotFoundError("No proof of payment was attached.")
        response = HttpResponse(bytes(payment.proof), content_type=payment.proof_type)
        return set_download(response, payment.proof_name)


# --- subscriptions and renewals -------------------------------------------------------------------


class SubscriptionListView(ConsoleViewMixin, APIView):
    permission_required = roles.BILLING_VIEW

    @extend_schema(
        tags=TAGS,
        summary="Subscriptions tab (02/08)",
        parameters=[
            OpenApiParameter("q"),
            OpenApiParameter("plan"),
            OpenApiParameter("status", enum=list(Subscription.Status.values)),
        ],
    )
    def get(self, request):
        queryset = reporting.subscriptions(request.query_params)
        paginator = PagePagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        owed = reporting.balance_by_school([sub.school_id for sub in page])
        return paginator.get_paginated_response(
            [s.subscription_row(sub, owed.get(sub.school_id)) for sub in page]
        )


class SubscriptionDetailView(ConsoleViewMixin, APIView):
    permission_required = VIEW_OR_MANAGE

    def _subscription(self, school_id) -> Subscription:
        found = (
            Subscription.objects.select_related("school", "plan", "next_plan")
            .filter(school__public_id=school_id)
            .first()
        )
        if found is None:
            raise NotFoundError("That school has no subscription.")
        return found

    def _body(self, sub: Subscription) -> dict:
        owed = reporting.balance_by_school([sub.school_id])
        addons = SubscriptionAddOn.objects.select_related("addon", "billed_on").filter(
            school_id=sub.school_id
        )
        today = timezone.localdate()
        return {
            **s.subscription_row(sub, owed.get(sub.school_id)),
            "next_period": invoicing.next_period(sub, today=today).as_dict(),
            "addons": [
                {
                    "id": row.pk,
                    "addon": plans.addon_row(row.addon),
                    "quantity": row.quantity,
                    "billed_on": row.billed_on.number if row.billed_on else None,
                }
                for row in addons
            ],
            "invoices": [
                s.invoice_row(i, today, sub.held)
                for i in Invoice.objects.select_related("school", "plan").filter(
                    school_id=sub.school_id
                )[:20]
            ],
        }

    @extend_schema(tags=TAGS, summary="A school's subscription")
    def get(self, request, school_id):
        return Response(s.plain(self._body(self._subscription(school_id))))

    @extend_schema(
        tags=TAGS,
        summary="Change the plan at renewal, or the discount",
        request=s.SubscriptionUpdateSerializer,
    )
    def patch(self, request, school_id):
        sub = self._subscription(school_id)
        data = s.SubscriptionUpdateSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        values = data.validated_data
        changes = []
        # The discount first, so a re-issued invoice (below) has it. Issued invoices keep
        # the discount they were issued with.
        if "discount" in values and values["discount"] != sub.discount:
            sub.discount = values["discount"]
            sub.save(update_fields=["discount", "updated_at"])
            changes.append(f"discount: {sub.get_discount_display()}")
        if "next_plan" in values:
            code = values["next_plan"]
            plan = Plan.objects.filter(code=code).first() if code else None
            if code and plan is None:
                raise ApiError(
                    "Choose one of the plans.",
                    code="invalid",
                    extra={"next_plan": ["Unknown plan."]},
                )
            checkout.switch_at_renewal(sub, plan, by=self.staff.user)
            changes.append(f"at renewal: {sub.renewal_plan.label}")
        if changes:
            common.audit(
                "billing.subscription_updated",
                target=sub.school,
                actor=self.staff.user,
                summary="; ".join(changes),
                request=request,
            )
        return Response(s.plain(self._body(sub)))


class SchoolAddOnView(ConsoleViewMixin, APIView):
    permission_required = roles.BILLING_MANAGE

    @extend_schema(
        tags=TAGS,
        summary="Give a school an add-on (billed on its next invoice)",
        request=s.SchoolAddOnSerializer,
    )
    def post(self, request, school_id):
        school = _school(school_id)
        data = s.SchoolAddOnSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        addon = AddOn.objects.filter(public_id=data.validated_data["addon"], is_active=True).first()
        if addon is None:
            raise ApiError(
                "Choose one of the add-ons.", code="invalid", extra={"addon": ["Unknown add-on."]}
            )
        row = SubscriptionAddOn.objects.create(
            school=school,
            addon=addon,
            quantity=data.validated_data["quantity"],
            added_by=self.staff.user,
        )
        common.audit(
            "billing.addon_added",
            target=school,
            actor=self.staff.user,
            summary=f"{addon.name} × {row.quantity}",
            request=request,
        )
        return Response({"id": row.pk}, status=status.HTTP_201_CREATED)


class SchoolAddOnDetailView(ConsoleViewMixin, APIView):
    permission_required = roles.BILLING_MANAGE

    @extend_schema(tags=TAGS, summary="Remove an add-on from a school")
    def delete(self, request, school_id, row_id):
        row = (
            SubscriptionAddOn.objects.select_related("addon")
            .filter(pk=row_id, school__public_id=school_id)
            .first()
        )
        if row is None:
            raise NotFoundError("That school doesn’t have that add-on.")
        if row.addon.charge == "once" and row.billed_on_id:
            raise ApiError("That one-off add-on is already invoiced.", code="already_invoiced")
        row.delete()
        common.audit(
            "billing.addon_removed",
            target=row.school,
            actor=self.staff.user,
            summary=row.addon.name,
            request=request,
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class RenewalsView(ConsoleViewMixin, APIView):
    permission_required = roles.BILLING_VIEW

    @extend_schema(
        tags=TAGS,
        summary="Renewal calendar (02/08)",
        parameters=[
            OpenApiParameter("from", description="YYYY-MM-DD (default: first of this month)"),
            OpenApiParameter("to", description="YYYY-MM-DD (default: end of next month)"),
        ],
    )
    def get(self, request):
        today = timezone.localdate()
        start = _date(request.query_params.get("from")) or today.replace(day=1)
        end = _date(request.query_params.get("to")) or _month_after_next(start) - timedelta(days=1)
        if end < start or (end - start).days > 400:
            raise ApiError("Choose up to about a year.", code="invalid")
        return Response(
            {"from": start, "to": end, "renewals": reporting.renewals(start, end, today)}
        )


def _first_of_next_month(day: date) -> date:
    return (day.replace(day=28) + timedelta(days=4)).replace(day=1)


def _month_after_next(day: date) -> date:
    """The first of the month after next: the default calendar shows two months."""
    return _first_of_next_month(_first_of_next_month(day))


def _date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as error:
        raise ApiError("Use dates like 2026-12-01.", code="invalid") from error


class ExtendView(ConsoleViewMixin, APIView):
    """Extend trial / grace (02/06): GET what can be extended, POST {kind, days, reason}."""

    permission_required = {"GET": roles.BILLING_VIEW, "POST": roles.BILLING_MANAGE}

    def _subscription(self, school_id) -> Subscription:
        found = (
            Subscription.objects.select_related("school", "plan")
            .filter(school__public_id=school_id)
            .first()
        )
        if found is None:
            raise NotFoundError("That school has no subscription.")
        return found

    @extend_schema(tags=TAGS, summary="What can be extended: the trial, unpaid invoices")
    def get(self, request, school_id):
        return Response(extensions.options(self._subscription(school_id)))

    @extend_schema(tags=TAGS, summary="Extend the trial or the grace period ({kind, days, reason})")
    def post(self, request, school_id):
        subscription = self._subscription(school_id)
        kind = request.data.get("kind")
        days, reason = request.data.get("days"), request.data.get("reason", "")
        if kind == "trial":
            extensions.extend_trial(subscription, days, reason, by=self.staff.user, request=request)
        elif kind == "grace":
            extensions.extend_grace(subscription, days, reason, by=self.staff.user, request=request)
        else:
            raise ApiError(
                "Choose the trial or the grace period.", code="invalid", extra={"kind": ["Choose."]}
            )
        subscription.refresh_from_db()
        return Response(extensions.options(subscription))

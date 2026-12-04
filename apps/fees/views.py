"""Fees API (school addresses only, optional module "fees"): overview (08/01), recording
payments (08/02), fee structures (08/11), invoices (08/12), discounts (08/13) and
defaulters (08/14). Parents see their own children's invoices and receipts."""

from decimal import Decimal

from django.db.models import Prefetch
from django.http import HttpResponse
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers, status
from rest_framework.exceptions import PermissionDenied
from rest_framework.generics import ListAPIView
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access.authentication import SchoolViewMixin
from apps.audit.services import record_event
from apps.core.csvexport import csv_rows
from apps.core.errors import ApiError, NotFoundError
from apps.people.models import Student
from apps.people.services import scope
from apps.tenancy.context import on_commit
from apps.timetable.services import term_for

from . import rules
from . import serializers as s
from .models import Discount, DiscountMember, FeeOptIn, FeeStructure, Invoice, Payment
from .services import (
    discounts,
    invoices,
    online,
    payments,
    pdf,
    plans,
    reminders,
    reports,
    structures,
)

TAG = ["School · fees"]
TERM = OpenApiParameter("term", description="Term id (default: the current term)")
VIEW, CREATE, EDIT, DELETE, EXPORT = (
    ("fees", a) for a in ("view", "create", "edit", "delete", "export")
)


def _valid(serializer_class, data, **kwargs):
    found = serializer_class(data=data, **kwargs)
    found.is_valid(raise_exception=True)
    return found.validated_data


def _whole_school(view) -> None:
    """School-wide figures are for staff who see the whole school, not parents."""
    if view.account.role.data_scope != "all":
        raise PermissionDenied(
            "Only staff who see the whole school can open this.", code="permission_denied"
        )


def _main_office(view) -> None:
    """Making the term's invoices covers every campus: staff limited to campuses can't."""
    from apps.campuses.services import allowed

    if allowed(view.account) is not None:
        raise PermissionDenied(
            "Term invoices for every campus are made by the main office.",
            code="permission_denied",
        )


def _campus_students(view):
    """Multi-Campus: the campus's students when limited (None: the whole school)."""
    from apps.campuses.services import limits, students_in

    ids = limits(view.account)
    return None if ids is None else students_in(ids).values("pk")


def _visible_invoices(view):
    students = scope.students_for(view.account).values("pk")
    return Invoice.objects.select_related("student", "term", "structure").filter(
        student__in=students
    )


def _invoice(view, invoice_id) -> Invoice:
    found = (
        _visible_invoices(view)
        .select_related("term__year", "carried_to")
        .filter(public_id=invoice_id)
        .first()
    )
    if found is None:
        raise NotFoundError("We couldn’t find that invoice.")
    return found


def _payment(view, payment_id) -> Payment:
    students = scope.students_for(view.account).values("pk")
    found = (
        Payment.objects.select_related("invoice__term", "student", "received_by")
        .filter(public_id=payment_id, student__in=students)
        .first()
    )
    if found is None:
        raise NotFoundError("We couldn’t find that payment.")
    return found


def _structure(structure_id) -> FeeStructure:
    found = (
        FeeStructure.objects.select_related("term")
        .prefetch_related("levels", "items")
        .filter(public_id=structure_id)
        .first()
    )
    if found is None:
        raise NotFoundError("We couldn’t find that fee structure.")
    return found


def _discount(discount_id) -> Discount:
    found = (
        Discount.objects.select_related("from_term", "until_term")
        .filter(public_id=discount_id)
        .first()
    )
    if found is None:
        raise NotFoundError("We couldn’t find that discount.")
    return found


def _csv(header, rows, name: str) -> HttpResponse:
    response = HttpResponse("".join(csv_rows(header, rows)), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{name}.csv"'
    return response


def _pdf(content: bytes, name: str) -> HttpResponse:
    response = HttpResponse(content, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{name}.pdf"'
    return response


def _money(value) -> str:
    return s.amount(value)


# --- overview ---------------------------------------------------------------------------------


class OverviewView(SchoolViewMixin, APIView):
    permission_required = VIEW

    @extend_schema(tags=TAG, summary="Fees overview (08/01)", parameters=[TERM])
    def get(self, request):
        _whole_school(self)
        term = term_for(request.query_params.get("term"))
        data = reports.overview(term, students=_campus_students(self))
        grid = structures.grid(term)
        return Response(
            {
                "term": s.ref(term, term.name),
                "expected": _money(data["expected"]),
                "collected": _money(data["collected"]),
                "collected_rate": data["collected_rate"],
                "outstanding": _money(data["outstanding"]),
                "owing_students": data["owing_students"],
                "overdue_students": data["overdue_students"],
                "today": {
                    "amount": _money(data["today"]),
                    "count": data["today_count"],
                    "momo": data["momo_today"],
                },
                "by_method": [{**m, "amount": _money(m["amount"])} for m in data["by_method"]],
                "by_stage": [
                    {**r, "expected": _money(r["expected"]), "collected": _money(r["collected"])}
                    for r in data["by_stage"]
                ],
                "recent_payments": [s.payment_row(p) for p in data["recent"]],
                "fee_grid": {
                    "structures": grid["structures"],
                    "items": [
                        {**row, "amounts": {k: _money(v) for k, v in row["amounts"].items()}}
                        for row in grid["items"]
                    ],
                },
            }
        )


# --- terms ------------------------------------------------------------------------------------


class TermListView(SchoolViewMixin, APIView):
    """The terms fees are set for: the current year's and a draft (next) year's. The fees
    office often has no Academic setup access, so it can't read the years list itself."""

    permission_required = VIEW

    @extend_schema(tags=TAG, summary="Terms to choose from")
    def get(self, request):
        from apps.academics.models import AcademicYear, Term

        try:
            current = term_for()
        except ApiError:
            current = None
        found = (
            Term.objects.select_related("year")
            .filter(year__status__in=(AcademicYear.Status.CURRENT, AcademicYear.Status.DRAFT))
            .order_by("starts_on")
        )
        return Response(
            {
                "current": str(current.public_id) if current else None,
                "results": [
                    {
                        "id": str(t.public_id),
                        "name": t.name,
                        "year": t.year.name,
                        "label": f"{t.name} · {t.year.short_name or t.year.name}",
                        "starts_on": t.starts_on,
                        "ends_on": t.ends_on,
                    }
                    for t in found
                ],
            }
        )


# --- structures --------------------------------------------------------------------------------


def _structure_campus(view, data: dict, *, keep=None) -> dict:
    """Multi-Campus: a limited person's structures are for one of their campuses."""
    from apps.campuses import services as campuses

    if not campuses.on():
        data.pop("campus", None)
        return data
    if campuses.allowed(view.account) is not None:
        data = dict(data)
        data["campus"] = campuses.check_campus(view.account, data.get("campus", keep))
    return data


def _own_campus(view, structure) -> None:
    """A limited person changes only their own campuses' structures."""
    from apps.campuses import services as campuses

    mine = campuses.allowed(view.account)
    if mine is not None and structure.campus_id not in mine:
        raise PermissionDenied(
            "This fee structure is for every campus or another one: ask the main office.",
            code="permission_denied",
        )


class StructureListView(SchoolViewMixin, APIView):
    permission_required = {"GET": VIEW, "POST": CREATE}

    @extend_schema(tags=TAG, summary="Fee structures (08/11)", parameters=[TERM])
    def get(self, request):
        term = term_for(request.query_params.get("term"))
        from apps.campuses.services import limit_by_campus_field

        found = limit_by_campus_field(
            self.account,
            FeeStructure.objects.filter(term=term)
            .select_related("term", "campus")
            .prefetch_related("levels", "items"),
        )
        return Response([s.structure_data(st) for st in found])

    @extend_schema(tags=TAG, summary="New fee structure", request=s.StructureInputSerializer)
    def post(self, request):
        data = _structure_campus(self, _valid(s.StructureInputSerializer, request.data))
        structure = structures.save(data, by=request.user, request=request._request)
        return Response(
            s.structure_data(_structure(structure.public_id)), status=status.HTTP_201_CREATED
        )


class StructureDetailView(SchoolViewMixin, APIView):
    permission_required = {"GET": VIEW, "PATCH": EDIT, "DELETE": DELETE}

    @extend_schema(tags=TAG, summary="Fee structure")
    def get(self, request, structure_id):
        return Response(s.structure_data(_structure(structure_id)))

    @extend_schema(tags=TAG, summary="Change a fee structure", request=s.StructureInputSerializer)
    def patch(self, request, structure_id):
        structure = _structure(structure_id)
        _own_campus(self, structure)
        data = _valid(s.StructureInputSerializer, request.data, partial=True)
        if "campus" in data:
            data = _structure_campus(self, data, keep=structure.campus)
        structures.save(data, structure=structure, by=request.user, request=request._request)
        return Response(s.structure_data(_structure(structure_id)))

    @extend_schema(tags=TAG, summary="Delete a fee structure (no invoices yet)")
    def delete(self, request, structure_id):
        structure = _structure(structure_id)
        _own_campus(self, structure)
        structures.delete(structure, by=request.user, request=request._request)
        return Response(status=status.HTTP_204_NO_CONTENT)


class StructureCopyView(SchoolViewMixin, APIView):
    permission_required = CREATE

    @extend_schema(
        tags=TAG, summary="Copy a fee structure to another term", request=s.CopyInputSerializer
    )
    def post(self, request, structure_id):
        data = _valid(s.CopyInputSerializer, request.data)
        new = structures.copy(
            _structure(structure_id), data["term"], by=request.user, request=request._request
        )
        return Response(s.structure_data(_structure(new.public_id)), status=status.HTTP_201_CREATED)


class OptInView(SchoolViewMixin, APIView):
    """Feeding, the school bus: optional items a student takes."""

    permission_required = EDIT

    @extend_schema(
        tags=TAG, summary="Opt a student in or out of an optional item", request=s.OptInSerializer
    )
    def post(self, request):
        data = _valid(s.OptInSerializer, request.data)
        name = data["item_name"].strip()
        if data["opted_in"]:
            FeeOptIn.objects.get_or_create(student=data["student"], item_name=name)
        else:
            FeeOptIn.objects.filter(student=data["student"], item_name__iexact=name).delete()
        taken = FeeOptIn.objects.filter(student=data["student"]).values_list("item_name", flat=True)
        return Response({"student": str(data["student"].public_id), "opted_in": list(taken)})


# --- discounts --------------------------------------------------------------------------------


class DiscountListView(SchoolViewMixin, APIView):
    permission_required = {"GET": VIEW, "POST": CREATE}

    @extend_schema(tags=TAG, summary="Discounts & scholarships (08/13)", parameters=[TERM])
    def get(self, request):
        _whole_school(self)
        term = term_for(request.query_params.get("term"))
        data = discounts.overview(term)
        return Response(
            {
                "students_with_discount": data["students_with_discount"],
                "share_of_students": data["share_of_students"],
                "value_this_term": _money(data["value_this_term"]),
                "scholarships": data["scholarships"],
                "waiting_approval": data["waiting_approval"],
                "can_approve": discounts.can_approve(self.account),
                "results": [s.discount_data(d) for d in data["rows"]],
            }
        )

    @extend_schema(
        tags=TAG, summary="New discount or scholarship", request=s.DiscountInputSerializer
    )
    def post(self, request):
        data = _valid(s.DiscountInputSerializer, request.data)
        discount = discounts.save(
            data, account=self.account, request=request._request, school=self.school
        )
        return Response(s.discount_data(discount), status=status.HTTP_201_CREATED)


class DiscountDetailView(SchoolViewMixin, APIView):
    permission_required = {"GET": VIEW, "PATCH": EDIT, "DELETE": DELETE}

    @extend_schema(tags=TAG, summary="Discount, with its students")
    def get(self, request, discount_id):
        _whole_school(self)
        discount = _discount(discount_id)
        members = DiscountMember.objects.select_related("student").filter(discount=discount)
        return Response(
            {**s.discount_data(discount), "students": [s.member_data(m) for m in members]}
        )

    @extend_schema(tags=TAG, summary="Change a discount", request=s.DiscountInputSerializer)
    def patch(self, request, discount_id):
        data = _valid(s.DiscountInputSerializer, request.data, partial=True)
        discount = discounts.save(
            data,
            discount=_discount(discount_id),
            account=self.account,
            request=request._request,
            school=self.school,
        )
        return Response(s.discount_data(discount))

    @extend_schema(tags=TAG, summary="Delete a discount (invoices already made keep it)")
    def delete(self, request, discount_id):
        discount = _discount(discount_id)
        discount.delete(by=request.user)
        record_event(
            "fees.discount_deleted",
            actor=request.user,
            target=discount,
            summary=discount.name,
            request=request._request,
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class DiscountApproveView(SchoolViewMixin, APIView):
    permission_required = EDIT

    @extend_schema(tags=TAG, summary="Approve a discount and its students (School Admin)")
    def post(self, request, discount_id):
        count = discounts.approve(
            _discount(discount_id),
            account=self.account,
            request=request._request,
            school=self.school,
        )
        return Response({"approved": count})


# --- invoices ---------------------------------------------------------------------------------

INVOICE_FILTERS = [
    TERM,
    OpenApiParameter(
        "status", enum=["unpaid", "part_paid", "paid", "overdue", "owing", "cancelled", "carried"]
    ),
    OpenApiParameter("class", description="Class name, e.g. JHS 1A"),
    OpenApiParameter("q", description="Invoice number, student name or admission number"),
]


class InvoiceListView(SchoolViewMixin, ListAPIView):
    permission_required = VIEW

    def get_queryset(self):
        return invoices.search(_visible_invoices(self), self.request.query_params)

    @extend_schema(tags=TAG, summary="Invoices (08/12)", parameters=INVOICE_FILTERS)
    def get(self, request, *args, **kwargs):
        today = timezone.localdate()
        page = self.paginate_queryset(self.get_queryset())
        return self.get_paginated_response([s.invoice_row(i, today) for i in page])


class InvoiceExportView(SchoolViewMixin, APIView):
    permission_required = EXPORT

    @extend_schema(
        tags=TAG,
        summary="Invoices as CSV",
        parameters=INVOICE_FILTERS,
        responses={(200, "text/csv"): bytes},
    )
    def get(self, request):
        _whole_school(self)
        rows = invoices.search(_visible_invoices(self), request.query_params)
        return _csv(
            reports.INVOICES_HEADER,
            reports.invoices_csv_rows(rows, timezone.localdate()),
            "invoices",
        )


class InvoicePreviewView(SchoolViewMixin, APIView):
    permission_required = CREATE

    @extend_schema(
        tags=TAG, summary="Preview a term's invoices before generating", parameters=[TERM]
    )
    def get(self, request):
        _whole_school(self)
        _main_office(self)
        data = invoices.preview(
            term_for(request.query_params.get("term")),
            transport="transport" in self.school.enabled_modules,
            hostel="hostel" in self.school.enabled_modules,
        )
        return Response(
            {
                "term": s.ref(data["term"], data["term"].name),
                "already_invoiced": data["already_invoiced"],
                "students": data["students"],
                "total": _money(data["total"]),
                "groups": [
                    {
                        "structure": s.ref(g["structure"], g["structure"].name),
                        "levels": g["levels"],
                        "students": g["students"],
                        "per_student": _money(g["per_student"]),
                        "total": _money(g["total"]),
                        "discounts": _money(g["discounts"]),
                        "with_discount": g["with_discount"],
                        "carried": g["carried"],
                    }
                    for g in data["groups"]
                ],
            }
        )


class InvoiceGenerateView(SchoolViewMixin, APIView):
    permission_required = CREATE

    @extend_schema(
        tags=TAG,
        summary="Generate the term's invoices (background job)",
        request=s.GenerateInputSerializer,
    )
    def post(self, request):
        _whole_school(self)
        _main_office(self)
        from .tasks import generate_invoices

        data = _valid(s.GenerateInputSerializer, request.data)
        term = data.get("term") or term_for()
        if not FeeStructure.objects.filter(term=term, status=FeeStructure.Status.ACTIVE).exists():
            raise ApiError(
                f"Make a fee structure active for {term.name} first.", code="no_structure"
            )
        school_pk, user_pk = self.school.pk, request.user.pk
        on_commit(
            lambda: generate_invoices.delay(
                school_pk, term.pk, carry=data["carry_balances"], send=data["send"], user_pk=user_pk
            )
        )
        return Response(
            {"queued": True, "term": s.ref(term, term.name)}, status=status.HTTP_202_ACCEPTED
        )


class InvoiceDetailView(SchoolViewMixin, APIView):
    permission_required = VIEW

    @extend_schema(tags=TAG, summary="Invoice, with lines and payments")
    def get(self, request, invoice_id):
        return Response(s.invoice_data(_invoice(self, invoice_id)))


class InvoicePdfView(SchoolViewMixin, APIView):
    permission_required = VIEW

    @extend_schema(tags=TAG, summary="Invoice PDF", responses={(200, "application/pdf"): bytes})
    def get(self, request, invoice_id):
        invoice = _invoice(self, invoice_id)
        return _pdf(pdf.invoice_pdf(invoice), invoice.number)


class InvoiceCancelView(SchoolViewMixin, APIView):
    permission_required = DELETE

    @extend_schema(
        tags=TAG, summary="Cancel an invoice (no payments on it)", request=s.CancelInputSerializer
    )
    def post(self, request, invoice_id):
        data = _valid(s.CancelInputSerializer, request.data)
        invoice = invoices.cancel(
            _invoice(self, invoice_id),
            reason=data["reason"],
            by=request.user,
            request=request._request,
        )
        return Response(s.invoice_data(invoice))


class InvoiceRemindView(SchoolViewMixin, APIView):
    permission_required = EDIT

    @extend_schema(tags=TAG, summary="Send a fee reminder SMS to the guardian")
    def post(self, request, invoice_id):
        result = reminders.remind_one(
            self.school, _invoice(self, invoice_id), by=request.user, request=request._request
        )
        return Response(result)


class InvoicePlanView(SchoolViewMixin, APIView):
    permission_required = EDIT

    @extend_schema(
        tags=TAG, summary="Set a payment plan (promised to pay)", request=s.PlanInputSerializer
    )
    def put(self, request, invoice_id):
        data = _valid(s.PlanInputSerializer, request.data)
        invoice = _invoice(self, invoice_id)
        plans.save(
            invoice,
            data["instalments"],
            note=data.get("note", ""),
            by=request.user,
            request=request._request,
        )
        return Response(s.invoice_data(invoice))


# --- payments ---------------------------------------------------------------------------------

PAYMENT_FILTERS = [
    OpenApiParameter("method", enum=list(rules.METHODS)),
    OpenApiParameter("from", description="From date (YYYY-MM-DD)"),
    OpenApiParameter("to", description="To date (YYYY-MM-DD)"),
    OpenApiParameter("state", enum=Payment.State.values),
    OpenApiParameter("q", description="Receipt, reference, invoice or student"),
]


def _visible_payments(view):
    students = scope.students_for(view.account).values("pk")
    return Payment.objects.select_related("invoice", "student", "received_by").filter(
        student__in=students
    )


class PaymentListView(SchoolViewMixin, ListAPIView):
    permission_required = {"GET": VIEW, "POST": CREATE}

    def get_queryset(self):
        return payments.search(_visible_payments(self), self.request.query_params)

    @extend_schema(tags=TAG, summary="Payments", parameters=PAYMENT_FILTERS)
    def get(self, request, *args, **kwargs):
        page = self.paginate_queryset(self.get_queryset())
        return self.get_paginated_response([s.payment_row(p) for p in page])

    @extend_schema(tags=TAG, summary="Record a payment (08/02)", request=s.PaymentInputSerializer)
    def post(self, request):
        _whole_school(self)
        data = _valid(s.PaymentInputSerializer, request.data)
        invoice = _invoice(self, data["invoice"].public_id)
        payment = payments.record(
            self.school, invoice, data, account=self.account, request=request._request
        )
        invoice.refresh_from_db()
        return Response(
            {"payment": s.payment_row(payment), "invoice": s.invoice_row(invoice)},
            status=status.HTTP_201_CREATED,
        )


class PaymentExportView(SchoolViewMixin, APIView):
    permission_required = EXPORT

    @extend_schema(
        tags=TAG,
        summary="Payments as CSV",
        parameters=PAYMENT_FILTERS,
        responses={(200, "text/csv"): bytes},
    )
    def get(self, request):
        _whole_school(self)
        rows = payments.search(_visible_payments(self), request.query_params)
        return _csv(reports.PAYMENTS_HEADER, reports.payments_csv_rows(rows), "payments")


class PaymentDetailView(SchoolViewMixin, APIView):
    permission_required = VIEW

    @extend_schema(tags=TAG, summary="Payment")
    def get(self, request, payment_id):
        return Response(s.payment_row(_payment(self, payment_id)))


class ReceiptView(SchoolViewMixin, APIView):
    permission_required = VIEW

    @extend_schema(tags=TAG, summary="Receipt PDF", responses={(200, "application/pdf"): bytes})
    def get(self, request, payment_id):
        payment = _payment(self, payment_id)
        return _pdf(pdf.receipt(payment), payment.receipt_number)


class ResendReceiptView(SchoolViewMixin, APIView):
    permission_required = CREATE

    @extend_schema(tags=TAG, summary="Send the receipt to the guardian again")
    def post(self, request, payment_id):
        payment = _payment(self, payment_id)
        told = payments.send_receipt(self.school, payment)
        return Response({"sms": told.sms, "email": told.email, "app": told.app})


class PaymentReverseView(SchoolViewMixin, APIView):
    permission_required = DELETE

    @extend_schema(
        tags=TAG,
        summary="Reverse a payment (a mistake or a bounced cheque)",
        request=s.ReverseInputSerializer,
    )
    def post(self, request, payment_id):
        data = _valid(s.ReverseInputSerializer, request.data)
        payment = payments.reverse(
            _payment(self, payment_id),
            reason=data["reason"],
            by=request.user,
            request=request._request,
        )
        return Response(s.payment_row(payment))


# --- defaulters --------------------------------------------------------------------------------

DEFAULTER_FILTERS = [
    OpenApiParameter("term", description="Term id (default: every term)"),
    OpenApiParameter("class", description="Class name"),
    OpenApiParameter("min_owed", description="Owing at least (GH₵)"),
    OpenApiParameter("days_late", description="At least this many days late"),
    OpenApiParameter("promised", enum=["1"]),
    OpenApiParameter("q"),
]


def _term_or_none(request):
    term_id = request.query_params.get("term")
    return term_for(term_id) if term_id else None


class DefaulterListView(SchoolViewMixin, ListAPIView):
    permission_required = VIEW

    @extend_schema(tags=TAG, summary="Defaulters (08/14)", parameters=DEFAULTER_FILTERS)
    def get(self, request, *args, **kwargs):
        _whole_school(self)
        today = timezone.localdate()
        term = _term_or_none(request)
        rows = reports.defaulters(
            term, request.query_params, today=today, students=_campus_students(self)
        )
        page = self.paginate_queryset(rows)
        response = self.get_paginated_response(
            [
                {
                    **s.invoice_row(i, today),
                    "last_reminder": i.last_reminder,
                    "promised": i.plans_count > 0,
                    "over_30_days": rules.days_late(i.due_on, today) > 30,
                }
                for i in page
            ]
        )
        summary = reports.defaulter_summary(term, today=today)
        response.data["summary"] = {**summary, "owed": _money(summary["owed"])}
        return response


class DefaulterExportView(SchoolViewMixin, APIView):
    permission_required = EXPORT

    @extend_schema(
        tags=TAG,
        summary="Defaulters as CSV",
        parameters=DEFAULTER_FILTERS,
        responses={(200, "text/csv"): bytes},
    )
    def get(self, request):
        _whole_school(self)
        today = timezone.localdate()
        rows = reports.defaulters(
            _term_or_none(request),
            request.query_params,
            today=today,
            students=_campus_students(self),
        )
        return _csv(
            reports.DEFAULTERS_HEADER, reports.defaulters_csv_rows(rows, today), "defaulters"
        )


class DefaulterRemindView(SchoolViewMixin, APIView):
    permission_required = EDIT

    @extend_schema(
        tags=TAG,
        summary="Send reminders (chosen, or everyone overdue)",
        request=s.RemindInputSerializer,
    )
    def post(self, request):
        _whole_school(self)
        data = _valid(s.RemindInputSerializer, request.data)
        if data["all_overdue"]:
            chosen = list(
                reports.defaulters(
                    _term_or_none(request),
                    request.query_params,
                    students=_campus_students(self),
                )
            )
        else:
            chosen = data["invoices"]
        return Response(
            reminders.remind(self.school, chosen, by=request.user, request=request._request)
        )


# --- parents ----------------------------------------------------------------------------------


class ChildrenFeesView(SchoolViewMixin, APIView):
    """The parent portal's Fees page: each child's balance, invoices and receipts."""

    permission_required = VIEW

    @extend_schema(tags=TAG, summary="My children's fees")
    def get(self, request):
        today = timezone.localdate()
        children = (
            Student.objects.filter(guardian_links__guardian__account=self.account)
            .distinct()
            .prefetch_related(
                Prefetch(
                    "invoices",
                    queryset=Invoice.objects.select_related("term").exclude(
                        state=Invoice.State.CANCELLED
                    ),
                ),
                Prefetch(
                    "payments",
                    queryset=Payment.objects.select_related(
                        "invoice", "student", "received_by"
                    ).filter(state=Payment.State.RECORDED),
                ),
            )
        )
        rows = []
        can_pay = online.open_to_parents(self.school)
        for child in children:
            child_invoices = list(child.invoices.all())
            rows.append(
                {
                    **s.student_ref(child),
                    "pay_online": can_pay,
                    "balance": _money(sum((i.balance for i in child_invoices), rules.ZERO)),
                    "invoices": [s.invoice_row(i, today) for i in child_invoices],
                    "payments": [s.payment_row(p) for p in child.payments.all()],
                }
            )
        return Response(rows)


# --- paying online (parents) ------------------------------------------------------------------


class PayOnlineInputSerializer(serializers.Serializer):
    amount = serializers.DecimalField(max_digits=12, decimal_places=2)
    method = serializers.ChoiceField(["momo", "card"])


class PayOnlineView(SchoolViewMixin, APIView):
    """A parent pays an invoice by Mobile Money or card (Paystack's checkout)."""

    permission_required = VIEW

    @extend_schema(tags=TAG, summary="Paying this invoice online: what can be paid")
    def get(self, request, invoice_id):
        return Response(
            _plain(online.options(self.school, _invoice(self, invoice_id), self.account))
        )

    @extend_schema(
        tags=TAG,
        summary="Start paying online: returns Paystack's checkout link",
        request=PayOnlineInputSerializer,
    )
    def post(self, request, invoice_id):
        data = _valid(PayOnlineInputSerializer, request.data)
        started = online.start(
            self.school,
            _invoice(self, invoice_id),
            account=self.account,
            amount=data["amount"],
            method=data["method"],
            request=request._request,
        )
        return Response(_plain(started), status=status.HTTP_201_CREATED)


class OnlineVerifyView(SchoolViewMixin, APIView):
    """After Paystack sends the parent back (?checkout=<reference>): did it go through?"""

    permission_required = VIEW

    @extend_schema(tags=TAG, summary="Check an online payment")
    def post(self, request, reference):
        checkout = online.find(reference)
        _invoice(self, checkout.invoice.public_id)  # 404 unless it's an invoice they can see
        checkout = online.confirm(self.school, reference)
        return Response(_plain(online.checkout_data(checkout)))


def _plain(data):
    """Decimals as "1450.00" strings, like the rest of the fees API."""
    if isinstance(data, dict):
        return {key: _plain(value) for key, value in data.items()}
    if isinstance(data, list):
        return [_plain(value) for value in data]
    if isinstance(data, Decimal):
        return _money(data)
    return data

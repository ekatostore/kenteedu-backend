"""Request bodies for the billing APIs, and how invoices, payments and subscriptions are sent
back. Money goes out as strings ("9600.00")."""

from decimal import Decimal

from rest_framework import serializers

from apps.core.ghana import format_ghana_phone
from apps.core.serializers import GhanaPhoneField

from . import rules
from .models import Invoice, Payment
from .services import reporting

MONEY = {"max_digits": 12, "decimal_places": 2, "min_value": Decimal("0")}


# --- console: pricing ------------------------------------------------------------------------


class PlanFieldsSerializer(serializers.Serializer):
    label = serializers.CharField(min_length=2, max_length=60)
    per = serializers.ChoiceField(list(rules.CYCLES))
    price_per_student = serializers.DecimalField(
        max_digits=10, decimal_places=2, min_value=Decimal("0"), max_value=Decimal("10000")
    )
    minimum_charge = serializers.DecimalField(**MONEY)
    grace_days = serializers.IntegerField(min_value=0, max_value=90)
    free_sms_credits = serializers.IntegerField(min_value=0, max_value=10_000_000)
    includes_optional_modules = serializers.BooleanField()
    available_for_new = serializers.BooleanField()
    is_active = serializers.BooleanField()


class PlanUpdateSerializer(PlanFieldsSerializer):
    code = serializers.SlugField(max_length=20)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            if name != "code":
                field.required = False


class PlanCreateSerializer(PlanFieldsSerializer):
    code = serializers.SlugField(max_length=20)
    minimum_charge = serializers.DecimalField(**MONEY, default=Decimal("0"))
    free_sms_credits = serializers.IntegerField(min_value=0, max_value=10_000_000, default=0)
    includes_optional_modules = serializers.BooleanField(default=True)
    available_for_new = serializers.BooleanField(default=True)
    is_active = serializers.BooleanField(default=True)


class TaxLineSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=40)
    percent = serializers.DecimalField(
        max_digits=5, decimal_places=2, min_value=Decimal("0"), max_value=Decimal("50")
    )

    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        return {"name": value["name"].strip(), "percent": str(value["percent"])}


class PolicySerializer(serializers.Serializer):
    after_grace = serializers.ChoiceField(list(rules.AFTER_GRACE), required=False)
    send_reminders = serializers.BooleanField(required=False)
    company_address = serializers.CharField(max_length=200, allow_blank=True, required=False)
    bank_details = serializers.CharField(max_length=1000, allow_blank=True, required=False)
    tax_lines = TaxLineSerializer(many=True, required=False)


class PricingSerializer(serializers.Serializer):
    plans = PlanUpdateSerializer(many=True, required=False)
    policy = PolicySerializer(required=False)


class AddOnSerializer(serializers.Serializer):
    name = serializers.CharField(min_length=2, max_length=80)
    price = serializers.DecimalField(**MONEY)
    price_is_minimum = serializers.BooleanField(default=False)
    charge = serializers.ChoiceField(list(rules.ADDON_CHARGES))
    applies_to = serializers.ChoiceField(list(rules.ADDON_APPLIES), default="all")
    sms_credits = serializers.IntegerField(min_value=0, max_value=1_000_000, default=0)
    is_active = serializers.BooleanField(default=True)


# --- console: invoices and payments ----------------------------------------------------------


class InvoiceItemSerializer(serializers.Serializer):
    description = serializers.CharField(max_length=200)
    quantity = serializers.IntegerField(min_value=1, max_value=100_000)
    unit_price = serializers.DecimalField(**MONEY)


class InvoiceAddOnSerializer(serializers.Serializer):
    addon = serializers.UUIDField()
    quantity = serializers.IntegerField(min_value=1, max_value=1000, default=1)


class CreateInvoiceSerializer(serializers.Serializer):
    school = serializers.UUIDField()
    kind = serializers.ChoiceField(["next_period", "custom"])
    items = InvoiceItemSerializer(many=True, required=False, default=list)
    addons = InvoiceAddOnSerializer(many=True, required=False, default=list)
    students = serializers.IntegerField(min_value=0, max_value=rules.MAX_STUDENTS, required=False)
    due_on = serializers.DateField(required=False)
    send = serializers.BooleanField(default=True)

    def validate(self, attrs):
        if attrs["kind"] == "custom" and not (attrs["items"] or attrs["addons"]):
            raise serializers.ValidationError({"items": ["Add at least one line."]})
        if attrs["kind"] == "custom" and not attrs.get("due_on"):
            raise serializers.ValidationError({"due_on": ["Choose the due date."]})
        return attrs


class RecordPaymentSerializer(serializers.Serializer):
    amount = serializers.DecimalField(max_digits=12, decimal_places=2)
    received_on = serializers.DateField()
    method = serializers.ChoiceField(list(rules.METHODS))
    network = serializers.ChoiceField(
        list(rules.NETWORKS), required=False, allow_blank=True, default=""
    )
    reference = serializers.CharField(max_length=80, required=False, allow_blank=True, default="")
    note = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")
    proof = serializers.FileField(required=False, allow_null=True)
    restore_access = serializers.BooleanField(default=False)
    email_receipt = serializers.BooleanField(default=True)


class ReasonSerializer(serializers.Serializer):
    reason = serializers.CharField(min_length=3, max_length=300)


class SendRemindersSerializer(serializers.Serializer):
    invoices = serializers.ListField(
        child=serializers.CharField(max_length=20), required=False, max_length=500
    )


class SubscriptionUpdateSerializer(serializers.Serializer):
    next_plan = serializers.SlugField(max_length=20, allow_null=True, required=False)
    discount = serializers.ChoiceField(["none", "early_adopter", "sister_school"], required=False)


class SchoolAddOnSerializer(serializers.Serializer):
    addon = serializers.UUIDField()
    quantity = serializers.IntegerField(min_value=1, max_value=1000, default=1)


# --- school --------------------------------------------------------------------------------


class QuoteSerializer(serializers.Serializer):
    plan = serializers.SlugField(max_length=20)
    students = serializers.IntegerField(min_value=1, max_value=rules.MAX_STUDENTS, required=False)


class CheckoutSerializer(QuoteSerializer):
    students = serializers.IntegerField(min_value=1, max_value=rules.MAX_STUDENTS)
    method = serializers.ChoiceField(list(rules.CHECKOUT_METHODS))
    network = serializers.ChoiceField(
        list(rules.NETWORKS), required=False, allow_blank=True, default=""
    )
    # A blank number is allowed (CharField returns "" before the Ghana check runs).
    phone = GhanaPhoneField(required=False, allow_blank=True, default="")


class SwitchPlanSerializer(serializers.Serializer):
    plan = serializers.SlugField(max_length=20, allow_null=True)


class BillingDetailsSerializer(serializers.Serializer):
    contact_name = serializers.CharField(max_length=150, required=False, allow_blank=True)
    contact_role = serializers.CharField(max_length=60, required=False, allow_blank=True)
    email = serializers.EmailField(required=False, allow_blank=True)
    phone = GhanaPhoneField(required=False, allow_blank=True)
    tax_id = serializers.CharField(max_length=30, required=False, allow_blank=True)
    method = serializers.ChoiceField(list(rules.CHECKOUT_METHODS), required=False)
    momo_network = serializers.ChoiceField(list(rules.NETWORKS), required=False, allow_blank=True)
    momo_number = GhanaPhoneField(required=False, allow_blank=True)  # blank clears it


# --- out ---------------------------------------------------------------------------------------


def money(value) -> str:
    return f"{rules.money(value):.2f}"


def plain(data):
    """Money as strings ("9600.00") all the way down, as everywhere else in the API."""
    if isinstance(data, Decimal):
        return money(data)
    if isinstance(data, dict):
        return {key: plain(value) for key, value in data.items()}
    if isinstance(data, list | tuple):
        return [plain(value) for value in data]
    return data


def invoice_row(invoice: Invoice, today, held: str | None = None) -> dict:
    held = reporting.held_for(invoice) if held is None else held
    school = invoice.school
    return {
        "number": invoice.number,
        "school": {"id": str(school.public_id), "name": school.name, "slug": school.slug},
        "kind": invoice.kind,
        "plan": {"code": invoice.plan.code, "label": invoice.plan.label, "per": invoice.plan.per}
        if invoice.plan
        else None,
        "period": invoice.period_label,
        "period_starts_on": invoice.period_starts_on,
        "period_ends_on": invoice.period_ends_on,
        "students": invoice.students if invoice.kind != Invoice.Kind.TRIAL else None,
        "total": money(invoice.total),
        "paid": money(invoice.amount_paid),
        "balance": money(invoice.balance),
        "issued_on": invoice.issued_on,
        "due_on": invoice.due_on,
        **reporting.status_of(invoice, today, held),
    }


def payment_row(payment: Payment) -> dict:
    invoice = payment.invoice
    return {
        "id": str(payment.public_id),
        "receipt_number": payment.receipt_number,
        "invoice": invoice.number,
        "school": {"id": str(invoice.school.public_id), "name": invoice.school.name},
        "amount": money(payment.amount),
        "received_on": payment.received_on,
        "method": payment.method,
        "method_label": rules.METHODS.get(payment.method, payment.method),
        "network": payment.network,
        "reference": payment.reference,
        "note": payment.note,
        "source": payment.source,
        "source_label": payment.get_source_display(),
        "provider_fee": money(payment.provider_fee) if payment.provider_fee is not None else None,
        "has_proof": bool(payment.proof_name),
        "state": payment.state,
        "recorded_by": payment.recorded_by.full_name
        if payment.recorded_by
        else payment.recorded_by_label,
        "recorded_at": payment.created_at,
        "reverse_reason": payment.reverse_reason,
    }


def invoice_detail(invoice: Invoice, today) -> dict:
    from .services import common

    held = reporting.held_for(invoice)
    to = invoice.billed_to or {}
    contact = common.contact(invoice.school)
    payments = invoice.payments.select_related("recorded_by", "invoice__school").order_by(
        "received_on", "created_at"
    )
    profile = common.profile(invoice.school)
    return {
        **invoice_row(invoice, today, held),
        "billed_to": to,
        "tenant": to.get("tenant") or f"{invoice.school.slug} · {invoice.school.tenant_code}",
        "lines": [
            {
                "kind": line.kind,
                "description": line.description,
                "quantity": line.quantity,
                "unit_price": money(line.unit_price),
                "amount": money(line.amount),
            }
            for line in invoice.lines.all()
        ],
        "subtotal": money(invoice.subtotal),
        "tax": money(invoice.tax),
        "credit": money(invoice.credit),
        "grace_ends_on": invoice.grace_ends_on,
        "days_overdue": rules.days_overdue(invoice.due_on, today)
        if invoice.balance > 0 and invoice.state == Invoice.State.OPEN
        else 0,
        "void_reason": invoice.void_reason,
        "replaced_by": invoice.replaced_by.number if invoice.replaced_by_id else None,
        "school_held": held,
        "history": [
            {
                "kind": e.kind,
                "text": e.text,
                "occurred_at": e.occurred_at,
                "by": e.by.full_name if e.by else "",
            }
            for e in invoice.events.select_related("by").all()
        ],
        "payments": [payment_row(p) for p in payments],
        "record_defaults": {
            "amount": money(invoice.balance),
            "received_on": today,
            "method": "momo" if profile.method == "momo" else "bank",
            "restore_access": bool(held),
            "email_receipt": bool(contact["email"]),
            "email": contact["email"],
        },
        "contact": {
            **contact,
            "phone_display": format_ghana_phone(contact["phone"]) if contact["phone"] else "",
        },
    }


def subscription_row(subscription, balance) -> dict:
    school = subscription.school
    return {
        "school": {
            "id": str(school.public_id),
            "name": school.name,
            "slug": school.slug,
            "status": school.status,
        },
        "plan": {
            "code": subscription.plan.code,
            "label": subscription.plan.label,
            "per": subscription.plan.per,
        },
        "next_plan": {"code": subscription.next_plan.code, "label": subscription.next_plan.label}
        if subscription.next_plan
        else None,
        "status": subscription.status,
        "status_label": subscription.get_status_display(),
        "held": subscription.held,
        "discount": subscription.discount,
        "period_starts_on": subscription.period_starts_on,
        "renews_on": subscription.renews_on,
        "trial_ends_on": subscription.trial_ends_on,
        "students_billed": subscription.students_billed,
        "estimated_students": subscription.estimated_students,
        "balance": money(balance or 0),
    }

from django.utils import timezone
from rest_framework import serializers

from apps.academics.models import GradeLevel, Term
from apps.campuses.models import Campus
from apps.people.models import Student

from . import rules
from .models import Discount, FeeStructure, Invoice, Payment
from .services import discounts as discount_service
from .services import invoices as invoice_service
from .services import structures as structure_service

MONEY = {"max_digits": 12, "decimal_places": 2}


class PublicId(serializers.SlugRelatedField):
    def __init__(self, queryset, **kwargs):
        super().__init__(slug_field="public_id", queryset=queryset, **kwargs)


def ref(obj, name=None) -> dict | None:
    if obj is None:
        return None
    return {"id": str(obj.public_id), "name": name if name is not None else str(obj)}


def amount(value) -> str:
    """Money goes out as a string ("1450.00") so nothing is lost to floating point."""
    return f"{rules.money(value):.2f}"


def student_ref(student) -> dict:
    return {
        "id": str(student.public_id),
        "full_name": student.full_name,
        "admission_number": student.admission_number,
    }


# --- structures ---------------------------------------------------------------------------------


class ItemSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=80)
    amount = serializers.DecimalField(**MONEY, min_value=0)
    required = serializers.BooleanField(default=True)
    who_pays = serializers.ChoiceField(list(rules.WHO_PAYS), default="all")
    is_tuition = serializers.BooleanField(required=False)

    def validate(self, attrs):
        # A PATCH is partial, which skips field defaults even inside the list, but a list of
        # items always replaces the old one whole: fill in the defaults here.
        attrs.setdefault("who_pays", "all")
        attrs.setdefault("required", True)
        if attrs["who_pays"] in ("opted_in", "transport", "boarders"):
            attrs["required"] = False
        return attrs


class StructureInputSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=80)
    term = PublicId(Term.objects.all())
    levels = PublicId(GradeLevel.objects.all(), many=True)
    due_on = serializers.DateField(required=False, allow_null=True)
    status = serializers.ChoiceField(FeeStructure.Status.values, default="draft")
    allow_part_payments = serializers.BooleanField(default=True)
    max_instalments = serializers.IntegerField(
        min_value=1, max_value=12, required=False, allow_null=True
    )
    late_fee = serializers.DecimalField(**MONEY, min_value=0, required=False, allow_null=True)
    sibling_discount = serializers.BooleanField(default=True)
    campus = PublicId(Campus.objects.all(), required=False, allow_null=True)
    items = ItemSerializer(many=True, required=False)

    def validate_items(self, items):
        names = [i["name"].strip().lower() for i in items]
        if len(names) != len(set(names)):
            raise serializers.ValidationError("Each fee item needs its own name.")
        return items


class CopyInputSerializer(serializers.Serializer):
    term = PublicId(Term.objects.all())


def structure_data(structure: FeeStructure) -> dict:
    return {
        "id": str(structure.public_id),
        "name": structure.name,
        "term": ref(structure.term, structure.term.name),
        "levels": [ref(lv, lv.name) for lv in structure.levels.all()],
        "due_on": structure.due_on,
        "status": structure.status,
        "status_label": structure.get_status_display(),
        "allow_part_payments": structure.allow_part_payments,
        "max_instalments": structure.max_instalments,
        "late_fee": amount(structure.late_fee) if structure.late_fee is not None else None,
        "sibling_discount": structure.sibling_discount,
        "campus": ref(structure.campus, structure.campus.name) if structure.campus_id else None,
        "items": [
            {
                "id": i.pk,
                "name": i.name,
                "amount": amount(i.amount),
                "required": i.required,
                "who_pays": i.who_pays,
                "who_pays_label": rules.WHO_PAYS[i.who_pays],
                "is_tuition": i.is_tuition,
            }
            for i in structure.items.all()
        ],
        "required_total": amount(structure_service.required_total(structure)),
        "invoices": structure.invoices.count(),
    }


# --- discounts ---------------------------------------------------------------------------------


class DiscountInputSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=80)
    rule = serializers.ChoiceField(list(rules.DISCOUNT_RULES), default="manual")
    kind = serializers.ChoiceField(Discount.Kind.values, default="percent")
    value = serializers.DecimalField(**MONEY)
    applies_to = serializers.ChoiceField(["all", "tuition"], default="all")
    from_term = PublicId(Term.objects.all(), required=False, allow_null=True)
    until_term = PublicId(Term.objects.all(), required=False, allow_null=True)
    early_until = serializers.DateField(required=False, allow_null=True)
    needs_approval = serializers.BooleanField(
        required=False, help_text="Ignored: anything the fees office adds needs approval."
    )
    active = serializers.BooleanField(default=True)
    students = PublicId(Student.objects.all(), many=True, required=False)


def discount_data(discount: Discount, row=None) -> dict:
    return {
        "id": str(discount.public_id),
        "name": discount.name,
        "rule": discount.rule,
        "rule_label": rules.DISCOUNT_RULES[discount.rule],
        "kind": discount.kind,
        "value": f"{discount.value:.2f}",
        "applies_to": discount.applies_to,
        "description": discount_service.describe(discount),
        "from_term": ref(discount.from_term, discount.from_term.name)
        if discount.from_term
        else None,
        "until_term": ref(discount.until_term, discount.until_term.name)
        if discount.until_term
        else None,
        "early_until": discount.early_until,
        "needs_approval": discount.needs_approval,
        "awaiting_approval": discount.awaiting_approval,
        "approved_by": discount.approved_by.full_name if discount.approved_by else None,
        "approved_at": discount.approved_at,
        "active": discount.active,
        "students_this_term": getattr(row or discount, "students", None),
        "chosen_students": getattr(row or discount, "chosen", None),
        "waiting_approval": getattr(row or discount, "waiting", None),
    }


def member_data(member) -> dict:
    return {
        **student_ref(member.student),
        "approved_at": member.approved_at,
        "approved": member.approved_at is not None,
    }


# --- invoices ---------------------------------------------------------------------------------


class GenerateInputSerializer(serializers.Serializer):
    term = PublicId(Term.objects.all(), required=False)
    carry_balances = serializers.BooleanField(default=True)
    send = serializers.BooleanField(default=True)


class CancelInputSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=300)


def invoice_row(invoice: Invoice, today=None) -> dict:
    status = invoice_service.status_of(invoice, today)
    return {
        "id": str(invoice.public_id),
        "number": invoice.number,
        "student": student_ref(invoice.student),
        "class_name": invoice.class_name,
        "term": ref(invoice.term, invoice.term.name),
        "issued_on": invoice.issued_on,
        "due_on": invoice.due_on,
        "total": amount(invoice.total),
        "paid": amount(invoice.paid),
        "balance": amount(invoice.balance),
        "status": status,
        "status_label": rules.STATUSES[status],
        "days_late": rules.days_late(invoice.due_on, today or timezone.localdate())
        if status == "overdue"
        else 0,
        "sent_at": invoice.sent_at,
    }


def payment_row(payment: Payment) -> dict:
    return {
        "id": str(payment.public_id),
        "receipt_number": payment.receipt_number,
        "invoice": {"id": str(payment.invoice.public_id), "number": payment.invoice.number},
        "student": student_ref(payment.student),
        "class_name": payment.invoice.class_name,
        "amount": amount(payment.amount),
        "paid_on": payment.paid_on,
        "method": payment.method,
        "method_label": rules.METHODS[payment.method],
        "network": payment.network,
        "network_label": rules.NETWORKS.get(payment.network, ""),
        "reference": payment.reference,
        "payer_phone": payment.payer_phone,
        "note": payment.note,
        "state": payment.state,
        "received_by": payment.received_by.get_full_name() if payment.received_by else "",
        "online": payment.online,
        "reversed_at": payment.reversed_at,
        "reverse_reason": payment.reverse_reason,
        "created_at": payment.created_at,
    }


def invoice_data(invoice: Invoice) -> dict:
    plan = invoice.plans.order_by("-created_at").first()
    return {
        **invoice_row(invoice),
        "lines": [
            {"description": ln.description, "amount": amount(ln.amount), "kind": ln.kind}
            for ln in invoice.lines.all()
        ],
        "payments": [
            payment_row(p)
            for p in invoice.payments.select_related("invoice", "student", "received_by")
        ],
        "plan": {"instalments": plan.instalments, "note": plan.note, "created_at": plan.created_at}
        if plan
        else None,
        "carried_from": [i.number for i in invoice.carried_from.all()],
        "carried_to": invoice.carried_to.number if invoice.carried_to else None,
        "last_reminder": (
            invoice.reminders.first().created_at if invoice.reminders.exists() else None
        ),
        "allow_part_payments": invoice.structure.allow_part_payments if invoice.structure else True,
        "max_instalments": invoice.structure.max_instalments if invoice.structure else None,
        # Money paid online that couldn't go on the invoice: the fees office sorts it out.
        "online_problems": [
            {
                "reference": c.reference,
                "amount": amount(c.paid_amount or c.amount),
                "problem": c.problem,
                "created_at": c.created_at,
            }
            for c in invoice.checkouts.filter(status="attention")
        ],
    }


# --- payments ---------------------------------------------------------------------------------


class PaymentInputSerializer(serializers.Serializer):
    invoice = PublicId(Invoice.objects.all())
    amount = serializers.DecimalField(**MONEY)
    method = serializers.ChoiceField(list(rules.METHODS))
    network = serializers.ChoiceField(list(rules.NETWORKS), required=False, allow_blank=True)
    reference = serializers.CharField(max_length=60, required=False, allow_blank=True)
    payer_phone = serializers.CharField(max_length=16, required=False, allow_blank=True)
    paid_on = serializers.DateField(required=False)
    note = serializers.CharField(max_length=300, required=False, allow_blank=True)
    send_receipt = serializers.BooleanField(default=True)


class ReverseInputSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=300)


class InstalmentSerializer(serializers.Serializer):
    due_on = serializers.DateField()
    amount = serializers.DecimalField(**MONEY)


class PlanInputSerializer(serializers.Serializer):
    instalments = InstalmentSerializer(many=True)
    note = serializers.CharField(max_length=300, required=False, allow_blank=True)


class RemindInputSerializer(serializers.Serializer):
    invoices = PublicId(Invoice.objects.all(), many=True, required=False)
    all_overdue = serializers.BooleanField(default=False)

    def validate(self, attrs):
        if not attrs.get("invoices") and not attrs["all_overdue"]:
            raise serializers.ValidationError("Choose invoices, or remind everyone overdue.")
        return attrs


class OptInSerializer(serializers.Serializer):
    student = PublicId(Student.objects.all())
    item_name = serializers.CharField(max_length=80)
    opted_in = serializers.BooleanField()

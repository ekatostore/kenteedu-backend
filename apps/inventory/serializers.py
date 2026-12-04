from rest_framework import serializers

from apps.exams.serializers import PublicId, ref
from apps.people.models import Staff, Student

from .models import MONEY, Asset, Item, Movement, RequestLine, StockRequest


class ItemSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=120, required=False)
    category = serializers.CharField(max_length=60, required=False, allow_blank=True)
    unit = serializers.CharField(max_length=20, required=False, allow_blank=True)
    code = serializers.CharField(max_length=30, required=False, allow_blank=True)
    location = serializers.CharField(max_length=80, required=False, allow_blank=True)
    reorder_level = serializers.IntegerField(min_value=0, max_value=1_000_000, required=False)
    price = serializers.DecimalField(**MONEY, required=False, allow_null=True)
    notes = serializers.CharField(max_length=300, required=False, allow_blank=True)
    active = serializers.BooleanField(required=False)
    opening = serializers.IntegerField(min_value=0, max_value=1_000_000, required=False)


MOVE_KINDS = ("received", "issued", "returned", "adjusted", "written_off")


class MoveSerializer(serializers.Serializer):
    quantity = serializers.IntegerField(min_value=1, max_value=1_000_000, required=False)
    counted = serializers.IntegerField(min_value=0, max_value=1_000_000, required=False)
    date = serializers.DateField(required=False)
    student = PublicId(Student.objects.all(), required=False, allow_null=True)
    staff = PublicId(Staff.objects.all(), required=False, allow_null=True)
    other = serializers.CharField(max_length=100, required=False, allow_blank=True)
    supplier = serializers.CharField(max_length=100, required=False, allow_blank=True)
    unit_cost = serializers.DecimalField(**MONEY, required=False, allow_null=True)
    reference = serializers.CharField(max_length=60, required=False, allow_blank=True)
    note = serializers.CharField(max_length=200, required=False, allow_blank=True)
    charge = serializers.BooleanField(default=True)
    charge_amount = serializers.DecimalField(**MONEY, required=False, allow_null=True)


class RequestLineInputSerializer(serializers.Serializer):
    item = PublicId(Item.objects.all())
    quantity = serializers.IntegerField(min_value=1, max_value=100_000)


class RequestInputSerializer(serializers.Serializer):
    lines = RequestLineInputSerializer(many=True)
    purpose = serializers.CharField(max_length=200, required=False, allow_blank=True)
    needed_by = serializers.DateField(required=False, allow_null=True)


class IssueLineSerializer(serializers.Serializer):
    line = serializers.IntegerField()
    quantity = serializers.IntegerField(min_value=0, max_value=100_000)


class IssueSerializer(serializers.Serializer):
    lines = IssueLineSerializer(many=True)
    note = serializers.CharField(max_length=200, required=False, allow_blank=True)


class DeclineSerializer(serializers.Serializer):
    note = serializers.CharField(max_length=200, required=False, allow_blank=True)


class AssetSerializer(serializers.Serializer):
    tag = serializers.CharField(max_length=20, required=False, allow_blank=True)
    name = serializers.CharField(max_length=120, required=False)
    category = serializers.CharField(max_length=60, required=False, allow_blank=True)
    serial_number = serializers.CharField(max_length=60, required=False, allow_blank=True)
    location = serializers.CharField(max_length=80, required=False, allow_blank=True)
    custodian = PublicId(Staff.objects.all(), required=False, allow_null=True)
    condition = serializers.ChoiceField(Asset.Condition.values, required=False)
    status = serializers.ChoiceField(Asset.Status.values, required=False)
    purchased_on = serializers.DateField(required=False, allow_null=True)
    cost = serializers.DecimalField(**MONEY, required=False, allow_null=True)
    supplier = serializers.CharField(max_length=100, required=False, allow_blank=True)
    warranty_until = serializers.DateField(required=False, allow_null=True)
    notes = serializers.CharField(max_length=300, required=False, allow_blank=True)


def _money(value) -> str | None:
    return f"{value:.2f}" if value is not None else None


def person(staff) -> dict | None:
    if staff is None:
        return None
    return {"id": str(staff.public_id), "full_name": staff.full_name}


def item_data(item: Item) -> dict:
    return {
        "id": str(item.public_id),
        "name": item.name,
        "category": item.category,
        "unit": item.unit,
        "code": item.code,
        "location": item.location,
        "reorder_level": item.reorder_level,
        "quantity": item.quantity,
        "low": item.low,
        "price": _money(item.price),
        "notes": item.notes,
        "active": item.active,
    }


def movement_data(movement: Movement) -> dict:
    student = movement.student
    return {
        "id": str(movement.public_id),
        "item": ref(movement.item, movement.item.name),
        "unit": movement.item.unit,
        "kind": movement.kind,
        "kind_label": movement.get_kind_display(),
        "quantity": movement.quantity,
        "balance": movement.balance,
        "date": movement.date,
        "student": ref(student, student.full_name) if student else None,
        "staff": person(movement.staff),
        "other": movement.other,
        "supplier": movement.supplier,
        "unit_cost": _money(movement.unit_cost),
        "reference": movement.reference,
        "note": movement.note,
        "charge": _money(movement.charge),
        "charged_on_invoice": movement.charged_on_invoice,
        "by": movement.by.full_name if movement.by else "",
    }


def line_data(line: RequestLine) -> dict:
    return {
        "id": line.pk,
        "item": ref(line.item, line.item.name),
        "unit": line.item.unit,
        "in_stock": line.item.quantity,
        "quantity": line.quantity,
        "issued": line.issued,
    }


def request_data(found: StockRequest) -> dict:
    return {
        "id": str(found.public_id),
        "requested_by": found.requested_by.full_name if found.requested_by else "",
        "purpose": found.purpose,
        "needed_by": found.needed_by,
        "status": found.status,
        "status_label": found.get_status_display(),
        "created_at": found.created_at,
        "decided_by": found.decided_by.full_name if found.decided_by else "",
        "decided_at": found.decided_at,
        "decision_note": found.decision_note,
        "lines": [line_data(line) for line in found.lines.select_related("item")],
    }


def asset_data(asset: Asset, *, logs: bool = False) -> dict:
    data = {
        "id": str(asset.public_id),
        "tag": asset.tag,
        "name": asset.name,
        "category": asset.category,
        "serial_number": asset.serial_number,
        "location": asset.location,
        "custodian": person(asset.custodian),
        "condition": asset.condition,
        "condition_label": asset.get_condition_display(),
        "status": asset.status,
        "status_label": asset.get_status_display(),
        "purchased_on": asset.purchased_on,
        "cost": _money(asset.cost),
        "supplier": asset.supplier,
        "warranty_until": asset.warranty_until,
        "notes": asset.notes,
    }
    if logs:
        data["history"] = [
            {
                "text": log.text,
                "at": log.created_at,
                "by": log.by.full_name if log.by else "",
            }
            for log in asset.logs.select_related("by")[:30]
        ]
    return data

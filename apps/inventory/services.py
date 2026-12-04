"""Inventory: stock items and their movements, staff requests to the store, student charges
on the fees invoice, and the asset register.

Who does what:
- The storekeeper and admins (whole-school staff whose role can edit inventory) keep the
  items, receive and issue stock, count it, decide requests and keep the asset register.
- Staff whose role can create inventory records (teachers and most staff) see the stock
  catalogue, ask the store for items and see the assets in their care.
"""

from datetime import date
from decimal import Decimal

from django.db.models import F, Q
from django.utils import timezone

from apps.audit.services import record_event
from apps.core.errors import ApiError, Conflict
from apps.people.models import Staff, Student
from apps.tenancy.context import atomic

from .models import Asset, AssetLog, Item, Movement, RequestLine, StockRequest

ITEM_FIELDS = ("name", "category", "unit", "code", "location", "reorder_level", "price", "notes")
ASSET_FIELDS = (
    "name",
    "category",
    "serial_number",
    "location",
    "custodian",
    "condition",
    "status",
    "purchased_on",
    "cost",
    "supplier",
    "warranty_until",
    "notes",
)
CATEGORY_SUGGESTIONS = [
    "Stationery",
    "Cleaning",
    "Uniforms",
    "Textbooks",
    "Science lab",
    "Sports",
    "Kitchen",
    "ICT",
    "Furniture",
    "Maintenance",
]
TAG_PREFIX = "AST-"
ATTENTION = {"poor", "broken"}


def denied(message: str) -> ApiError:
    return ApiError(message, code="permission_denied", status=403)


def invalid(message: str, field: str) -> ApiError:
    return ApiError(message, code="invalid", extra={field: [message]})


# --- who ----------------------------------------------------------------------------------------


def manages(account) -> bool:
    whole = account.role.data_scope == "all" or account.role.is_system
    return whole and "edit" in account.permission_map().get("inventory", [])


def can_request(account) -> bool:
    return "create" in account.permission_map().get("inventory", [])


def whole_school(account) -> bool:
    return account.role.data_scope == "all" or account.role.is_system


def staff_of(account) -> Staff | None:
    return Staff.objects.filter(account=account).first()


def storekeepers():
    from apps.access.models import SchoolAccount

    accounts = SchoolAccount.objects.select_related("user", "role").filter(
        status=SchoolAccount.Status.ACTIVE
    )
    return [a for a in accounts if manages(a)]


def _clean(value):
    return value.strip() if isinstance(value, str) else value


# --- items --------------------------------------------------------------------------------------


def save_item(data: dict, *, item: Item | None = None, account, request=None) -> Item:
    if not manages(account):
        raise denied("The storekeeper keeps the stock list.")
    name = (data.get("name", item.name if item else "") or "").strip()
    if not name:
        raise invalid("Give the item a name.", "name")
    if data.get("price") is not None and data["price"] < 0:
        raise invalid("A price can’t be below zero.", "price")
    opening = data.get("opening") or 0
    if item is None and opening < 0:
        raise invalid("Opening stock can’t be below zero.", "opening")
    with atomic():
        new = item is None
        item = item or Item()
        for key in (*ITEM_FIELDS, "active"):
            if key in data:
                setattr(item, key, _clean(data[key]))
        item.name = name
        item.unit = item.unit or "pieces"
        item.save()
        if new and opening:
            _record(
                item,
                Movement.Kind.RECEIVED,
                opening,
                account=account,
                note="Opening stock",
                day=timezone.localdate(),
            )
        record_event(
            "inventory.item_saved", actor=account.user, target=item, summary=name, request=request
        )
    return item


def delete_item(item: Item, *, account, request=None) -> None:
    if not manages(account):
        raise denied("The storekeeper keeps the stock list.")
    if item.movements.exists():
        raise Conflict(
            "This item has stock movements on record. Switch it off instead, so its history stays.",
            code="has_movements",
        )
    with atomic():
        item.delete(by=account.user)
        record_event(
            "inventory.item_deleted",
            actor=account.user,
            target=item,
            summary=item.name,
            request=request,
        )


def categories() -> list[str]:
    used = set(Item.objects.exclude(category="").values_list("category", flat=True))
    used |= set(Asset.objects.exclude(category="").values_list("category", flat=True))
    return sorted(used | set(CATEGORY_SUGGESTIONS), key=str.lower)


# --- movements ----------------------------------------------------------------------------------


def _record(item: Item, kind: str, quantity: int, *, account, day: date, **values) -> Movement:
    """Change the quantity on hand (the item row is locked by the caller's atomic block)."""
    item.quantity += quantity
    item.save(update_fields=["quantity", "updated_at"])
    return Movement.objects.create(
        item=item,
        kind=kind,
        quantity=quantity,
        balance=item.quantity,
        date=day,
        by=account.user,
        **values,
    )


def move(account, item: Item, kind: str, data: dict, *, school=None, request=None) -> Movement:
    """received / issued / returned / written_off take a quantity above zero; adjusted takes
    the quantity counted on the shelf."""
    if not manages(account):
        raise denied("The storekeeper records stock.")
    day = data.get("date") or timezone.localdate()
    if day > timezone.localdate():
        raise invalid("The date can’t be in the future.", "date")
    student, staff, other = data.get("student"), data.get("staff"), _clean(data.get("other", ""))
    values = {
        "note": _clean(data.get("note", "")),
        "reference": _clean(data.get("reference", "")),
        "request": data.get("stock_request"),
    }
    with atomic():
        item = Item.objects.select_for_update().get(pk=item.pk)
        if kind == Movement.Kind.ADJUSTED:
            counted = data.get("counted")
            if counted is None or counted < 0:
                raise invalid("Give the number counted.", "counted")
            quantity = counted - item.quantity
            values["note"] = values["note"] or "Stock count"
        else:
            quantity = data.get("quantity") or 0
            if quantity <= 0:
                raise invalid("Give a quantity above zero.", "quantity")
            if kind in {Movement.Kind.ISSUED, Movement.Kind.WRITTEN_OFF}:
                if quantity > item.quantity:
                    raise Conflict(
                        f"Only {item.quantity} {item.unit} of {item.name} in stock.",
                        code="not_enough",
                    )
                quantity = -quantity
        if kind == Movement.Kind.RECEIVED:
            values["supplier"] = _clean(data.get("supplier", ""))
            values["unit_cost"] = data.get("unit_cost")
        elif kind in {Movement.Kind.ISSUED, Movement.Kind.RETURNED}:
            if sum(bool(x) for x in (student, staff, other)) > 1:
                raise invalid("Issue to one student, member of staff or place.", "student")
            if kind == Movement.Kind.ISSUED and not (student or staff or other):
                raise invalid("Who is it for?", "student")
            if student is not None and student.status != Student.Status.ACTIVE:
                raise Conflict(f"{student.full_name} isn’t at the school now.", code="not_active")
            values.update(student=student, staff=staff, other=other)
        elif kind == Movement.Kind.WRITTEN_OFF and not values["note"]:
            raise invalid("Say why it’s written off (damaged, expired…).", "note")
        movement = _record(item, kind, quantity, account=account, day=day, **values)
        record_event(
            f"inventory.stock_{kind}",
            actor=account.user,
            target=movement,
            summary=f"{item.name} · {quantity:+d}",
            request=request,
        )
        if kind == Movement.Kind.ISSUED and student is not None:
            amount = data.get("charge_amount")
            if amount is None and data.get("charge", True) and item.price:
                amount = item.price * -quantity
            if amount:
                _charge(school, movement, Decimal(amount))
    _check_low(school, item)
    return movement


def _charge(school, movement: Movement, amount: Decimal) -> None:
    """Add the charge to the student's latest issued fees invoice when Fees is on; otherwise
    (or with no invoice yet) it's kept on the movement for the office to charge later."""
    if amount <= 0:
        raise invalid("A charge is above zero.", "charge_amount")
    movement.charge = amount
    movement.save(update_fields=["charge", "updated_at"])
    if school is None or "fees" not in (getattr(school, "enabled_modules", None) or []):
        return
    from apps.fees.models import Invoice, InvoiceLine
    from apps.fees.services.invoices import recompute

    invoice = (
        Invoice.objects.filter(student=movement.student, state=Invoice.State.ISSUED)
        .order_by("-term__starts_on", "-created_at")
        .first()
    )
    if invoice is None:
        return
    count = -movement.quantity
    InvoiceLine.objects.create(
        invoice=invoice,
        description=f"{movement.item.name} × {count}"[:120],
        amount=amount,
        kind="adjustment",
    )
    recompute(invoice)
    movement.charged_on_invoice = invoice.number
    movement.save(update_fields=["charged_on_invoice", "updated_at"])


def charge_now(account, movement: Movement, *, school=None) -> Movement:
    """A charge kept on the movement (no invoice then): put it on the invoice now."""
    if not manages(account):
        raise denied("The storekeeper charges issues.")
    if movement.charge is None or movement.charged_on_invoice or movement.student_id is None:
        raise Conflict("There’s nothing to charge on this issue.", code="nothing_to_charge")
    with atomic():
        _charge(school, movement, movement.charge)
    if not movement.charged_on_invoice:
        raise Conflict(
            "The student has no fees invoice this term yet. Try again once invoices are out.",
            code="no_invoice",
        )
    return movement


def _check_low(school, item: Item) -> None:
    from apps.communication.services import notify as notifier
    from apps.notifications.events import INVENTORY_LOW_STOCK

    item.refresh_from_db(fields=["quantity", "low_told_at", "reorder_level"])
    if not item.low:
        if item.low_told_at is not None:
            Item.objects.filter(pk=item.pk).update(low_told_at=None)
        return
    if item.low_told_at is not None or school is None:
        return
    told_at = timezone.now()
    Item.objects.filter(pk=item.pk).update(low_told_at=told_at)
    notifier.notify(
        school,
        INVENTORY_LOW_STOCK,
        accounts=storekeepers(),
        title=f"Low stock · {item.name}",
        body=f"{item.quantity} {item.unit} left (reorder at {item.reorder_level}).",
        link=f"/inventory/items/{item.public_id}",
        action_label="Open",
        dedupe=f"low_stock:{item.pk}:{told_at:%Y%m%d%H%M%S}",
    )


# --- requests -----------------------------------------------------------------------------------


def visible_requests(account):
    found = StockRequest.objects.select_related("staff", "requested_by", "decided_by")
    if manages(account):
        from apps.campuses.services import limit_people

        return limit_people(account, found, student=None)  # Multi-Campus (G4)
    return found.filter(requested_by=account.user)


def create_request(account, data: dict, *, school=None, request=None) -> StockRequest:
    if not can_request(account):
        raise denied("Your role can’t ask the store for items.")
    lines = data.get("lines") or []
    if not lines:
        raise invalid("Add at least one item.", "lines")
    seen = set()
    for line in lines:
        item = line["item"]
        if not item.active:
            raise Conflict(f"{item.name} isn’t stocked any more.", code="item_off")
        if item.pk in seen:
            raise invalid(f"{item.name} is on the list twice.", "lines")
        seen.add(item.pk)
    with atomic():
        found = StockRequest.objects.create(
            requested_by=account.user,
            staff=staff_of(account),
            purpose=_clean(data.get("purpose", "")),
            needed_by=data.get("needed_by"),
        )
        RequestLine.objects.bulk_create(
            [
                RequestLine(request=found, item=line["item"], quantity=line["quantity"])
                for line in lines
            ]
        )
        record_event(
            "inventory.request_made",
            actor=account.user,
            target=found,
            summary=", ".join(f"{line['item'].name} × {line['quantity']}" for line in lines)[:200],
            request=request,
        )
    _tell_store(school, found)
    return found


def _lines_text(found: StockRequest, *, issued=False) -> str:
    parts = [
        f"{line.item.name} × {line.issued if issued else line.quantity}"
        for line in found.lines.select_related("item")
        if not issued or line.issued
    ]
    return ", ".join(parts)


def _tell_store(school, found: StockRequest) -> None:
    from apps.communication.services import notify as notifier
    from apps.notifications.events import INVENTORY_REQUEST

    if school is None:
        return
    who = found.requested_by.full_name if found.requested_by else "Someone"
    notifier.notify(
        school,
        INVENTORY_REQUEST,
        accounts=[a for a in storekeepers() if a.user_id != found.requested_by_id],
        title=f"Store request · {who}",
        body=_lines_text(found) + (f". For: {found.purpose}" if found.purpose else ""),
        link=f"/inventory?tab=requests&request={found.public_id}",
        action_label="Review",
        dedupe=f"store_request:{found.pk}",
    )


def _tell_requester(school, found: StockRequest) -> None:
    from apps.access.models import SchoolAccount
    from apps.communication.services import notify as notifier
    from apps.notifications.events import INVENTORY_REQUEST_DONE

    if school is None or found.requested_by_id is None:
        return
    account = (
        SchoolAccount.objects.select_related("user", "role")
        .filter(user_id=found.requested_by_id)
        .first()
    )
    if account is None:
        return
    if found.status == StockRequest.Status.ISSUED:
        title = "Your store request is ready"
        body = f"Issued: {_lines_text(found, issued=True)}."
    else:
        title = "Your store request was declined"
        body = _lines_text(found)
    if found.decision_note:
        body += f" {found.decision_note}"
    notifier.notify(
        school,
        INVENTORY_REQUEST_DONE,
        accounts=[account],
        title=title,
        body=body,
        link=f"/inventory?tab=requests&request={found.public_id}",
        dedupe=f"store_request_done:{found.pk}",
    )


def issue_request(
    account, found: StockRequest, quantities: dict, *, note: str = "", school=None, request=None
) -> StockRequest:
    """`quantities`: line pk → how many to hand over now (up to what was asked for)."""
    if not manages(account):
        raise denied("The storekeeper issues requests.")
    if found.status != StockRequest.Status.WAITING:
        raise Conflict("This request has already been dealt with.", code=found.status)
    lines = {line.pk: line for line in found.lines.select_related("item")}
    if set(quantities) - set(lines):
        raise invalid("Some of these lines aren’t on the request.", "lines")
    if not any(q > 0 for q in quantities.values()):
        raise invalid("Issue at least one item, or decline the request.", "lines")
    for pk, quantity in quantities.items():
        if quantity > lines[pk].quantity:
            raise invalid(f"{lines[pk].item.name}: more than was asked for.", "lines")
    to = found.staff
    with atomic():
        for pk, quantity in quantities.items():
            if quantity <= 0:
                continue
            line = lines[pk]
            move(
                account,
                line.item,
                Movement.Kind.ISSUED,
                {
                    "quantity": quantity,
                    "staff": to,
                    "other": ""
                    if to
                    else (found.requested_by.full_name if found.requested_by else "Staff"),
                    "note": found.purpose,
                    "stock_request": found,
                },
                school=school,
            )
            line.issued = quantity
            line.save(update_fields=["issued", "updated_at"])
        found.status = StockRequest.Status.ISSUED
        found.decided_by = account.user
        found.decided_at = timezone.now()
        found.decision_note = _clean(note)[:200]
        found.save()
        record_event(
            "inventory.request_issued",
            actor=account.user,
            target=found,
            summary=_lines_text(found, issued=True)[:200],
            request=request,
        )
    _tell_requester(school, found)
    return found


def decline_request(
    account, found: StockRequest, *, note: str = "", school=None, request=None
) -> StockRequest:
    if not manages(account):
        raise denied("The storekeeper decides requests.")
    if found.status != StockRequest.Status.WAITING:
        raise Conflict("This request has already been dealt with.", code=found.status)
    with atomic():
        found.status = StockRequest.Status.DECLINED
        found.decided_by = account.user
        found.decided_at = timezone.now()
        found.decision_note = _clean(note)[:200]
        found.save()
        record_event(
            "inventory.request_declined",
            actor=account.user,
            target=found,
            summary=_lines_text(found)[:200],
            request=request,
        )
    _tell_requester(school, found)
    return found


def cancel_request(account, found: StockRequest, *, request=None) -> StockRequest:
    if found.requested_by_id != account.user_id:
        raise denied("Only the person who asked can cancel a request.")
    if found.status != StockRequest.Status.WAITING:
        raise Conflict("This request has already been dealt with.", code=found.status)
    with atomic():
        found.status = StockRequest.Status.CANCELLED
        found.save(update_fields=["status", "updated_at"])
        record_event(
            "inventory.request_cancelled",
            actor=account.user,
            target=found,
            summary=_lines_text(found)[:200],
            request=request,
        )
    return found


# --- assets -------------------------------------------------------------------------------------


def visible_assets(account):
    assets = Asset.objects.select_related("custodian")
    if manages(account) or whole_school(account):
        return assets
    return assets.filter(custodian__account=account)


def next_tag() -> str:
    highest = 0
    for tag in Asset.all_objects.filter(tag__startswith=TAG_PREFIX).values_list("tag", flat=True):
        digits = tag[len(TAG_PREFIX) :]
        if digits.isdigit():
            highest = max(highest, int(digits))
    return f"{TAG_PREFIX}{highest + 1:05d}"


def _changes(asset: Asset, data: dict) -> list[str]:
    said = []
    if "location" in data and _clean(data["location"]) != asset.location:
        said.append(f"Moved to {_clean(data['location']) or 'no set place'}")
    if "custodian" in data and data["custodian"] != asset.custodian:
        who = data["custodian"]
        said.append(f"Given to {who.full_name}" if who else "No longer with anyone")
    if "condition" in data and data["condition"] != asset.condition:
        said.append(f"Condition: {Asset.Condition(data['condition']).label.lower()}")
    if "status" in data and data["status"] != asset.status:
        said.append(Asset.Status(data["status"]).label)
    return said


def save_asset(data: dict, *, asset: Asset | None = None, account, request=None) -> Asset:
    if not manages(account):
        raise denied("The storekeeper keeps the asset register.")
    name = (data.get("name", asset.name if asset else "") or "").strip()
    if not name:
        raise invalid("Give the asset a name.", "name")
    tag = (data.get("tag") or (asset.tag if asset else "") or next_tag()).strip().upper()
    taken = Asset.objects.filter(tag__iexact=tag)
    if asset is not None:
        taken = taken.exclude(pk=asset.pk)
    if taken.exists():
        raise Conflict(f"Tag {tag} is already on another asset.", code="tag_taken")
    if data.get("cost") is not None and data["cost"] < 0:
        raise invalid("A cost can’t be below zero.", "cost")
    with atomic():
        said = _changes(asset, data) if asset is not None else ["Added to the register"]
        asset = asset or Asset()
        for key in ASSET_FIELDS:
            if key in data:
                setattr(asset, key, _clean(data[key]))
        asset.name, asset.tag = name, tag
        asset.save()
        AssetLog.objects.bulk_create(
            [AssetLog(asset=asset, text=text[:200], by=account.user) for text in said]
        )
        record_event(
            "inventory.asset_saved",
            actor=account.user,
            target=asset,
            summary=f"{tag} · {name}",
            request=request,
        )
    return asset


def delete_asset(asset: Asset, *, account, request=None) -> None:
    """For a record added by mistake; an asset that's gone is marked disposed of instead."""
    if not manages(account):
        raise denied("The storekeeper keeps the asset register.")
    with atomic():
        asset.delete(by=account.user)
        record_event(
            "inventory.asset_deleted",
            actor=account.user,
            target=asset,
            summary=f"{asset.tag} · {asset.name}",
            request=request,
        )


# --- figures ------------------------------------------------------------------------------------


def low_items():
    return Item.objects.filter(active=True, reorder_level__gt=0, quantity__lte=F("reorder_level"))


def summary(account=None) -> dict:
    """Stock and assets are the school's; requests the campuses in force (G4)."""
    assets = Asset.objects.exclude(status=Asset.Status.DISPOSED)
    waiting = StockRequest.objects.filter(status=StockRequest.Status.WAITING)
    if account is not None:
        waiting = visible_requests(account).filter(status=StockRequest.Status.WAITING)
    return {
        "items": Item.objects.filter(active=True).count(),
        "low": low_items().count(),
        "waiting": waiting.count(),
        "assets": assets.count(),
        "attention": assets.filter(
            Q(condition__in=ATTENTION) | Q(status__in=[Asset.Status.REPAIR, Asset.Status.MISSING])
        ).count(),
    }


def staff_choices():
    return Staff.objects.filter(status=Staff.Status.ACTIVE).order_by("last_name", "first_name")

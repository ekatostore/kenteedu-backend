"""Fee structures (screen 08/11): per term and grade levels, with items and payment rules.
A grade level has at most one active structure per term."""

from django.db.models import Q, Sum

from apps.academics.models import Term
from apps.audit.services import record_event
from apps.core.errors import ApiError, Conflict
from apps.tenancy.context import atomic

from .. import rules
from ..models import FeeItem, FeeStructure, Invoice

FIELDS = (
    "name",
    "due_on",
    "allow_part_payments",
    "max_instalments",
    "late_fee",
    "sibling_discount",
    "campus",
)


def required_total(structure: FeeStructure):
    """ "Required total per student" (items everyone pays)."""
    value = structure.items.filter(required=True, who_pays__in=("all", "family")).aggregate(
        total=Sum("amount")
    )["total"]
    return rules.money(value or 0)


def _check(structure: FeeStructure | None, term: Term, levels, status: str, campus=None) -> None:
    if not levels:
        raise ApiError(
            "Choose at least one grade level.",
            code="invalid",
            extra={"levels": ["Choose at least one grade level."]},
        )
    if status == FeeStructure.Status.ACTIVE:
        clash = FeeStructure.objects.filter(
            term=term, status=FeeStructure.Status.ACTIVE, levels__in=levels
        ).distinct()
        if campus is not None:
            # Multi-Campus: one active structure per level, term and campus; a structure for
            # every campus clashes with any campus's own.
            clash = clash.filter(Q(campus__isnull=True) | Q(campus=campus))
        if structure is not None:
            clash = clash.exclude(pk=structure.pk)
        other = clash.first()
        if other is not None:
            names = ", ".join(
                sorted(level.name for level in other.levels.filter(pk__in=[lv.pk for lv in levels]))
            )
            raise Conflict(
                f"{names} already {'has' if ',' not in names else 'have'} "
                f"“{other.name}” for {term.name}.",
                code="levels_taken",
                extra={"structure": other.name},
            )


def _items(structure: FeeStructure, items: list[dict]) -> None:
    if not items:
        raise ApiError(
            "Add at least one fee item.",
            code="invalid",
            extra={"items": ["Add at least one fee item."]},
        )
    structure.items.all().delete()
    FeeItem.objects.bulk_create(
        [
            FeeItem(
                structure=structure,
                name=item["name"].strip(),
                amount=rules.money(item["amount"]),
                required=item.get("required", True),
                who_pays=item.get("who_pays", "all"),
                is_tuition=item.get("is_tuition", "tuition" in item["name"].lower()),
                position=index,
            )
            for index, item in enumerate(items)
        ]
    )


def save(
    data: dict, *, structure: FeeStructure | None = None, by=None, request=None
) -> FeeStructure:
    term = data.get("term") or (structure.term if structure else None)
    levels = (
        data.get("levels")
        if "levels" in data
        else (list(structure.levels.all()) if structure else [])
    )
    status = data.get("status") or (structure.status if structure else FeeStructure.Status.DRAFT)
    if (
        structure is not None
        and structure.invoices.exists()
        and ("items" in data or "levels" in data or "term" in data or "campus" in data)
    ):
        raise Conflict(
            "Invoices have been made from this fee structure. Change the invoices, "
            "or make a new structure for the next term.",
            code="has_invoices",
        )
    campus = data.get("campus", structure.campus if structure else None)
    _check(structure, term, levels, status, campus)
    with atomic():
        if structure is None:
            structure = FeeStructure(term=term)
        structure.term = term
        structure.status = status
        for field in FIELDS:
            if field in data:
                setattr(structure, field, data[field])
        structure.save()
        structure.levels.set(levels)
        if "items" in data:
            _items(structure, data["items"])
        record_event(
            "fees.structure_saved",
            actor=by,
            target=structure,
            summary=f"{structure.name} · {structure.get_status_display()}",
            request=request,
        )
    return structure


def copy(structure: FeeStructure, term: Term, *, by=None, request=None) -> FeeStructure:
    """ "Copy from Term 1": the same items and rules, as a draft for another term."""
    with atomic():
        new = FeeStructure.objects.create(
            name=structure.name.replace(structure.term.name, term.name),
            term=term,
            status=FeeStructure.Status.DRAFT,
            **{f: getattr(structure, f) for f in FIELDS if f not in ("name", "due_on")},
        )
        new.levels.set(structure.levels.all())
        FeeItem.objects.bulk_create(
            [
                FeeItem(
                    structure=new,
                    name=i.name,
                    amount=i.amount,
                    required=i.required,
                    who_pays=i.who_pays,
                    is_tuition=i.is_tuition,
                    position=i.position,
                )
                for i in structure.items.all()
            ]
        )
        record_event(
            "fees.structure_copied",
            actor=by,
            target=new,
            summary=f"{structure.name} → {term.name}",
            request=request,
        )
    return new


def delete(structure: FeeStructure, *, by=None, request=None) -> None:
    if Invoice.objects.filter(structure=structure).exists():
        raise Conflict("Invoices have been made from this fee structure.", code="has_invoices")
    with atomic():
        structure.delete(by=by)
        record_event(
            "fees.structure_deleted",
            actor=by,
            target=structure,
            summary=structure.name,
            request=request,
        )


def grid(term: Term) -> dict:
    """The overview's table: each item's amount per level group (KG / Primary / JHS)."""
    structures = list(
        FeeStructure.objects.filter(term=term, status=FeeStructure.Status.ACTIVE).prefetch_related(
            "items", "levels"
        )
    )
    columns = [
        {"id": str(s.public_id), "name": s.name, "levels": [lv.name for lv in s.levels.all()]}
        for s in structures
    ]
    rows: dict[str, dict] = {}
    for structure in structures:
        for item in structure.items.all():
            row = rows.setdefault(
                item.name.lower(),
                {
                    "name": item.name,
                    "amounts": {},
                    "required": item.required,
                    "who_pays": item.who_pays,
                    "frequency": "Per term",
                },
            )
            row["amounts"][str(structure.public_id)] = item.amount
    return {"structures": columns, "items": list(rows.values())}

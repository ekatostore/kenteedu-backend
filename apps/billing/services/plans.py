"""Plans & pricing (02/07): the plans, what happens after the grace period, add-ons, and
what invoices say. Changes apply to invoices issued from now on, never to issued ones."""

from django.db import transaction

from apps.core.errors import ApiError, Conflict, NotFoundError
from apps.tenancy.models import Plan

from .. import rules
from ..models import AddOn, BillingPolicy, SubscriptionAddOn
from . import common, reporting

PLAN_FIELDS = (
    "label",
    "per",
    "price_per_student",
    "minimum_charge",
    "grace_days",
    "free_sms_credits",
    "includes_optional_modules",
    "available_for_new",
    "is_active",
)


def plan_row(plan: Plan, *, schools: int, term_price=None) -> dict:
    saving = (
        rules.savings_percent(term_price, plan.price_per_student)
        if term_price is not None and plan.per == "year"
        else 0
    )
    return {
        "code": plan.code,
        "label": plan.label,
        "per": plan.per,
        "cycle_label": rules.CYCLES[plan.per],
        "blurb": rules.cycle_blurb(plan.per, saving=saving),
        "price_per_student": plan.price_per_student,
        "minimum_charge": plan.minimum_charge,
        "grace_days": plan.grace_days,
        "free_sms_credits": plan.free_sms_credits,
        "includes_core_modules": True,  # always: the core can't be sold separately
        "includes_optional_modules": plan.includes_optional_modules,
        "available_for_new": plan.available_for_new,
        "is_active": plan.is_active,
        "schools": schools,
    }


def addon_row(addon: AddOn) -> dict:
    return {
        "id": str(addon.public_id),
        "name": addon.name,
        "price": addon.price,
        "price_is_minimum": addon.price_is_minimum,
        "price_display": rules.addon_price(
            addon.price, addon.charge, is_minimum=addon.price_is_minimum
        ),
        "charge": addon.charge,
        "charge_label": rules.ADDON_CHARGES[addon.charge],
        "applies_to": addon.applies_to,
        "applies_to_label": rules.ADDON_APPLIES[addon.applies_to],
        "sms_credits": addon.sms_credits,
        "is_active": addon.is_active,
    }


def policy_row(policy: BillingPolicy) -> dict:
    return {
        "after_grace": policy.after_grace,
        "after_grace_choices": [{"code": k, "label": v} for k, v in rules.AFTER_GRACE.items()],
        "send_reminders": policy.send_reminders,
        "reminder_days": list(rules.REMINDER_DAYS),
        "company_address": policy.company_address,
        "bank_details": policy.bank_details,
        "tax_lines": policy.tax_lines or [],
    }


def pricing() -> dict:
    Plan.ensure_defaults()
    AddOn.ensure_defaults()
    counts = reporting.plan_school_counts()
    plans = list(Plan.objects.all())
    term = next((p for p in plans if p.per == "term" and p.is_active), None)
    return {
        "plans": [
            plan_row(
                p, schools=counts.get(p.pk, 0), term_price=term.price_per_student if term else None
            )
            for p in plans
        ],
        "policy": policy_row(BillingPolicy.current()),
        "addons": [addon_row(a) for a in AddOn.objects.all()],
        "grace_choices": list(rules.GRACE_CHOICES),
        "cycles": [{"code": k, "label": v} for k, v in rules.CYCLES.items()],
    }


def _check_plan(values: dict, plan: Plan | None) -> None:
    active = values.get("is_active", plan.is_active if plan else True)
    if not active and plan is not None:
        others = Plan.objects.filter(is_active=True).exclude(pk=plan.pk)
        if not others.exists():
            raise ApiError("Keep at least one plan switched on.", code="last_plan")


def save_pricing(data: dict, *, by, request=None) -> dict:
    """ "Save pricing": every plan card and the policy, in one go."""
    changed = []
    with transaction.atomic(using="default"):
        for row in data.get("plans", []):
            plan = Plan.objects.select_for_update().filter(code=row["code"]).first()
            if plan is None:
                raise NotFoundError(f"There's no plan “{row['code']}”.")
            _check_plan(row, plan)
            fields = [f for f in PLAN_FIELDS if f in row and getattr(plan, f) != row[f]]
            for field in fields:
                setattr(plan, field, row[field])
            if fields:
                plan.save()
                changed.append(f"{plan.label}: {', '.join(fields)}")
        if "policy" in data:
            policy = BillingPolicy.objects.select_for_update().get(pk=BillingPolicy.current().pk)
            fields = [
                f
                for f in (
                    "after_grace",
                    "send_reminders",
                    "company_address",
                    "bank_details",
                    "tax_lines",
                )
                if f in data["policy"] and getattr(policy, f) != data["policy"][f]
            ]
            for field in fields:
                setattr(policy, field, data["policy"][field])
            if fields:
                policy.updated_by = by
                policy.save()
                changed.append(f"policy: {', '.join(fields)}")
        if changed:
            common.audit(
                "billing.pricing_saved",
                target=None,
                actor=by,
                summary="; ".join(changed)[:300],
                request=request,
            )
    return pricing()


def create_plan(data: dict, *, by, request=None) -> Plan:
    if Plan.objects.filter(code=data["code"]).exists():
        raise Conflict(
            "A plan with that code already exists.",
            code="code_taken",
            extra={"code": ["Already used."]},
        )
    with transaction.atomic(using="default"):
        plan = Plan.objects.create(
            code=data["code"], **{f: data[f] for f in PLAN_FIELDS if f in data}
        )
        common.audit(
            "billing.plan_created",
            target=plan,
            actor=by,
            summary=f"{plan.label} · {rules.cedis_short(plan.price_per_student)} "
            f"{rules.unit(plan.per)}",
            request=request,
        )
    return plan


def save_addon(data: dict, *, by, addon: AddOn | None = None, request=None) -> AddOn:
    with transaction.atomic(using="default"):
        if addon is None:
            addon = AddOn(position=AddOn.objects.count())
            action = "billing.addon_created"
        else:
            action = "billing.addon_updated"
        for field in (
            "name",
            "price",
            "price_is_minimum",
            "charge",
            "applies_to",
            "sms_credits",
            "is_active",
        ):
            if field in data:
                setattr(addon, field, data[field])
        addon.save()
        price = rules.addon_price(addon.price, addon.charge, is_minimum=addon.price_is_minimum)
        common.audit(
            action, target=addon, actor=by, summary=f"{addon.name} · {price}", request=request
        )
    return addon


def delete_addon(addon: AddOn, *, by, request=None) -> None:
    if SubscriptionAddOn.objects.filter(addon=addon).exists():
        raise Conflict("Schools have this add-on. Switch it off instead.", code="in_use")
    with transaction.atomic(using="default"):
        addon.delete(by=by)
        common.audit(
            "billing.addon_deleted", target=addon, actor=by, summary=addon.name, request=request
        )

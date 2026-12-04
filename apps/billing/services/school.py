"""What a school sees: Settings → Subscription (09/07) and the banner (09/09)."""

from datetime import date

from django.conf import settings
from django.db.models import Max, Q
from django.utils import timezone

from apps.core.ghana import format_ghana_phone
from apps.tenancy.models import Plan, Subscription

from .. import paystack, rules, school_data
from ..models import Invoice, Payment, SubscriptionAddOn
from . import common, invoicing, reporting

FOOTNOTE = (
    "Your subscription is billed by KenteEdu, not through the school’s own Fees module. "
    "Students are counted when each invoice is issued, two weeks before renewal."
)


def _subscription(school) -> Subscription | None:
    return (
        Subscription.objects.select_related("plan", "next_plan", "school")
        .filter(school_id=school.pk)
        .first()
    )


def notice(school, today: date | None = None) -> dict | None:
    """The banner. `school` is the request's SchoolRoute or a School."""
    today = today or timezone.localdate()
    subscription = _subscription(school)
    if subscription is None:
        return None
    owed = (
        invoicing.unpaid()
        .filter(school_id=school.pk, kind=Invoice.Kind.PERIOD)
        .order_by("due_on")
        .first()
    )
    plan = owed.plan if owed and owed.plan else subscription.plan
    return rules.notice(
        rules.NoticeFacts(
            plan_label=plan.label,
            school_status=school.status,
            trial_ends_on=subscription.trial_ends_on,
            invoice_number=owed.number if owed else None,
            balance=owed.balance if owed else None,
            due=owed.due_on if owed else None,
            grace_end=owed.grace_ends_on if owed else None,
            grace_days=plan.grace_days,
        ),
        today,
    )


def _plans(subscription: Subscription) -> list[dict]:
    plans = list(Plan.objects.filter(Q(is_active=True) | Q(pk=subscription.plan_id)))
    term = next((p for p in plans if p.per == "term"), None)
    rows = []
    for plan in plans:
        if plan.pk == subscription.plan_id:
            action = "current"
        elif subscription.next_plan_id == plan.pk:
            action = "switching"
        else:
            action = "switch_at_renewal"
        saving = (
            rules.savings_percent(term.price_per_student, plan.price_per_student)
            if term and plan.per == "year"
            else 0
        )
        rows.append(
            {
                "code": plan.code,
                "label": plan.label,
                "price_per_student": plan.price_per_student,
                "price_display": rules.cedis_short(plan.price_per_student),
                "unit": rules.unit(plan.per),
                "per": plan.per,
                "blurb": rules.school_blurb(plan.per),
                "features": rules.plan_features(
                    per=plan.per,
                    free_sms=plan.free_sms_credits,
                    grace_days=plan.grace_days,
                    includes_optional=plan.includes_optional_modules,
                    term_price=term.price_per_student if term else None,
                    price=plan.price_per_student,
                ),
                "saving_percent": saving,
                "current": plan.pk == subscription.plan_id,
                "action": action,
            }
        )
    return rows


def _history(school, today: date) -> list[dict]:
    invoices = (
        Invoice.objects.filter(school_id=school.pk)
        .exclude(state=Invoice.State.VOID)
        .annotate(
            paid_on=Max("payments__received_on", filter=Q(payments__state=Payment.State.RECORDED))
        )
        .order_by("-issued_on", "-number")[:24]
    )
    held = Subscription.objects.filter(school_id=school.pk).values_list("held", flat=True).first()
    return [
        {
            "number": i.number,
            "period": i.period_label,
            "students": i.students,
            "total": i.total,
            "balance": i.balance,
            "issued_on": i.issued_on,
            "due_on": i.due_on,
            "paid_on": i.paid_on if i.amount_paid >= i.total else None,
            **reporting.status_of(i, today, held or ""),
            "pdf_url": f"/api/v1/billing/invoices/{i.number}/pdf/",
        }
        for i in invoices
    ]


def _next_invoice(subscription: Subscription, today: date) -> dict | None:
    """'Next invoice GH₵ 31,200': the issued one, or what it would be today."""
    if subscription.status == Subscription.Status.CANCELLED:
        return None
    period = invoicing.next_period(subscription, today=today)
    issued = invoicing.open_period_invoice(subscription.school, period.starts_on)
    if issued is not None:
        return {
            "number": issued.number,
            "amount": issued.total,
            "balance": issued.balance,
            "due_on": issued.due_on,
            "period": issued.period_label,
            "students": issued.students,
            "estimate": False,
        }
    students = school_data.active_students(subscription.school)
    bill, _ = invoicing.plan_bill(
        subscription, subscription.renewal_plan, period, students=students, counted_on=today
    )
    return {
        "number": None,
        "amount": bill.total,
        "balance": bill.total,
        "due_on": rules.due_on(period, rules.issue_on(period)),
        "issued_on": max(rules.issue_on(period), today),
        "period": period.label,
        "students": students,
        "estimate": True,
    }


def _sms(subscription: Subscription) -> dict | None:
    if not subscription.period_starts_on or not subscription.renews_on:
        return None
    start, end = subscription.period_starts_on, subscription.renews_on
    extra = sum(
        row.addon.sms_credits * row.quantity
        for row in SubscriptionAddOn.objects.select_related("addon", "billed_on")
        .filter(school_id=subscription.school_id, addon__sms_credits__gt=0, billed_on__isnull=False)
        .exclude(billed_on__state=Invoice.State.VOID)
        if start <= row.billed_on.issued_on <= end or row.billed_on.period_starts_on == start
    )
    allowance = subscription.plan.free_sms_credits + extra
    used = school_data.sms_used(subscription.school, since=start, until=end)
    return {
        "allowance": allowance,
        "used": used,
        "left": max(allowance - used, 0),
        "since": start,
        "until": end,
    }


def page(school, today: date | None = None) -> dict:
    today = today or timezone.localdate()
    subscription = _subscription(school)
    if subscription is None:
        return {"subscription": None, "plans": [], "history": [], "notice": None}
    details = common.profile(subscription.school)
    who = common.contact(subscription.school)
    period_invoice = (
        Invoice.objects.filter(school_id=school.pk, period_starts_on=subscription.period_starts_on)
        .exclude(state=Invoice.State.VOID)
        .first()
        if subscription.period_starts_on
        else None
    )
    return {
        "subscription": {
            "plan": {"code": subscription.plan.code, "label": subscription.plan.label},
            "next_plan": {
                "code": subscription.next_plan.code,
                "label": subscription.next_plan.label,
            }
            if subscription.next_plan
            else None,
            "status": subscription.status,
            "status_label": subscription.get_status_display(),
            "period": {
                "label": period_invoice.period_label if period_invoice else "",
                "starts_on": subscription.period_starts_on,
                "ends_on": subscription.renews_on,
            },
            "renews_on": subscription.renews_on,
            "trial_ends_on": subscription.trial_ends_on,
            "students_billed": subscription.students_billed,
            "next_invoice": _next_invoice(subscription, today),
        },
        "plans": _plans(subscription),
        "history": _history(school, today),
        "billing_details": {
            "contact_name": who["name"],
            "contact_role": who["role"],
            "email": who["email"],
            "phone": who["phone"],
            "phone_display": format_ghana_phone(who["phone"]) if who["phone"] else "",
            "tax_id": details.tax_id,
            "method": details.method,
            "method_label": rules.CHECKOUT_METHODS.get(details.method, ""),
            "momo_network": details.momo_network,
            "momo_number": details.momo_number,
            "momo_number_display": format_ghana_phone(details.momo_number)
            if details.momo_number
            else "",
        },
        "sms": _sms(subscription),
        "payment": {
            "online": paystack.gateway() is not None,
            "methods": [{"code": k, "label": v} for k, v in rules.CHECKOUT_METHODS.items()],
            "networks": [{"code": k, "label": v} for k, v in rules.NETWORKS.items()],
            "public_key": settings.PAYSTACK_PUBLIC_KEY,
        },
        "notice": notice(school, today),
        "footnote": FOOTNOTE,
    }

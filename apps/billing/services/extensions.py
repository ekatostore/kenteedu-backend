"""Giving a school more time (the console's "Extend trial / grace"): up to 30 days at a
time, with a reason, in the invoice's history and the audit log.

- Trial: a school still on its trial gets a later end date (the GH₵ 0 trial invoice and the
  renewal date move with it).
- Grace: every unpaid subscription invoice gets a later "pay by" date; a school that billing
  had made read-only or locked gets full access back straight away.
"""

from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from apps.core.errors import ApiError, Conflict
from apps.tenancy.models import Subscription

from .. import rules
from ..models import Invoice
from . import access, common
from .invoicing import unpaid

MAX_DAYS = 30


def _unpaid(school):
    return unpaid().filter(school_id=school.pk, kind=Invoice.Kind.PERIOD).order_by("due_on")


def options(subscription: Subscription, *, today=None) -> dict:
    today = today or timezone.localdate()
    invoices = list(_unpaid(subscription.school))
    trial = subscription.status == Subscription.Status.TRIAL and subscription.trial_ends_on
    return {
        "max_days": MAX_DAYS,
        "trial": {
            "can": bool(trial),
            "ends_on": subscription.trial_ends_on.isoformat() if trial else None,
        },
        "grace": {
            "can": bool(invoices),
            "held": subscription.held,
            "invoices": [
                {
                    "number": invoice.number,
                    "due_on": invoice.due_on.isoformat(),
                    "grace_ends_on": invoice.grace_ends_on.isoformat(),
                    "balance": str(invoice.balance),
                    "overdue": invoice.grace_ends_on < today,
                }
                for invoice in invoices
            ],
        },
    }


def _check(days, reason: str) -> tuple[int, str]:
    try:
        days = int(days)
    except (TypeError, ValueError):
        days = 0
    if not 1 <= days <= MAX_DAYS:
        raise ApiError(
            f"Give between 1 and {MAX_DAYS} days.", code="invalid", extra={"days": ["1–30."]}
        )
    reason = (reason or "").strip()
    if len(reason) < 3:
        raise ApiError(
            "Say why (it goes in the history).", code="invalid", extra={"reason": ["Add a reason."]}
        )
    return days, reason[:200]


def extend_trial(
    subscription: Subscription, days, reason: str, *, by, request=None
) -> Subscription:
    days, reason = _check(days, reason)
    today = timezone.localdate()
    with transaction.atomic(using="default"):
        locked = (
            Subscription.objects.select_for_update()
            .select_related("school")
            .get(pk=subscription.pk)
        )
        if locked.status != Subscription.Status.TRIAL or not locked.trial_ends_on:
            raise Conflict("This school isn’t on a trial any more.", code="not_trial")
        old = locked.trial_ends_on
        new = max(old, today) + timedelta(days=days)
        locked.trial_ends_on = new
        fields = ["trial_ends_on", "updated_at"]
        if locked.renews_on == old or locked.renews_on is None or locked.renews_on < new:
            locked.renews_on = new
            fields.append("renews_on")
        locked.save(update_fields=fields)
        trial = Invoice.objects.filter(school_id=locked.school_id, kind=Invoice.Kind.TRIAL).first()
        if trial is not None:
            trial.period_ends_on = trial.due_on = trial.grace_ends_on = new
            trial.save(update_fields=["period_ends_on", "due_on", "grace_ends_on", "updated_at"])
            common.event(
                trial,
                "trial_extended",
                f"Trial extended {days} days to {rules.day_month_year(new)} "
                f"by {by.full_name}: {reason}",
                by=by,
            )
        common.audit(
            "billing.trial_extended",
            target=locked.school,
            actor=by,
            summary=f"{rules.day_month_year(old)} → {rules.day_month_year(new)} · {reason}",
            request=request,
        )
    return locked


def extend_grace(subscription: Subscription, days, reason: str, *, by, request=None) -> list[str]:
    """Returns the invoice numbers given more time."""
    days, reason = _check(days, reason)
    today = timezone.localdate()
    school = subscription.school
    with transaction.atomic(using="default"):
        invoices = list(_unpaid(school).select_for_update())
        if not invoices:
            raise Conflict("Nothing is waiting to be paid.", code="nothing_due")
        for invoice in invoices:
            new = max(invoice.grace_ends_on, today) + timedelta(days=days)
            invoice.grace_ends_on, invoice.grace_action_on = new, None
            invoice.save(update_fields=["grace_ends_on", "grace_action_on", "updated_at"])
            common.event(
                invoice,
                "grace_extended",
                f"Pay by {rules.day_month_year(new)} (+{days} days, {by.full_name}): {reason}",
                by=by,
            )
        common.audit(
            "billing.grace_extended",
            target=school,
            actor=by,
            summary=f"+{days} days · {', '.join(i.number for i in invoices)} · {reason}",
            request=request,
        )
    # Read-only or locked by billing: nothing is overdue now, so access comes back.
    access.release_if_settled(school, by=by, request=request, today=today)
    return [invoice.number for invoice in invoices]

"""After the grace period: read-only, locked, or a reminder only (the policy on 02/07).
Paying (or KenteEdu restoring access by hand) undoes only what billing did."""

from datetime import date, timedelta
from types import SimpleNamespace

from django.db import transaction
from django.utils import timezone

from apps.tenancy import lifecycle, statuses
from apps.tenancy.models import School, Subscription

from .. import rules
from ..models import BillingPolicy, Invoice
from . import common
from .invoicing import unpaid

SYSTEM = SimpleNamespace(user=None)
LOCK_MESSAGE = (
    "This school’s KenteEdu subscription has ended. Please contact KenteEdu to renew; your "
    "data is safe."
)


def overdue(school, today: date):
    """Unpaid subscription invoices whose grace period is over."""
    return unpaid().filter(school_id=school.pk, kind=Invoice.Kind.PERIOD, grace_ends_on__lt=today)


def apply_grace_policy(invoice: Invoice, *, today: date | None = None) -> str:
    """Once per invoice. Returns what happened: read_only, lock, remind or ''."""
    today = today or timezone.localdate()
    policy = BillingPolicy.current()
    with transaction.atomic(using="default"):
        locked = Invoice.objects.select_for_update().get(pk=invoice.pk)
        if locked.grace_action_on or locked.state != Invoice.State.OPEN or locked.balance <= 0:
            return ""
        school = School.objects.select_for_update().get(pk=locked.school_id)
        subscription = Subscription.objects.select_for_update().get(school=school)
        locked.grace_action_on = today
        locked.save(update_fields=["grace_action_on", "updated_at"])

        done = "remind"
        if subscription.held:
            text = "Grace period ended — school already restricted"
            done = ""
        elif policy.after_grace == "read_only" and school.status in {
            statuses.ACTIVE,
            statuses.TRIAL,
        }:
            school.status = statuses.READ_ONLY
            school.save()
            subscription.status = Subscription.Status.READ_ONLY
            subscription.held = "read_only"
            subscription.save(update_fields=["status", "held", "updated_at"])
            text = "Grace period ended — school set to read-only"
            done = "read_only"
        elif policy.after_grace == "lock" and school.status in statuses.SUSPENDABLE:
            lifecycle.suspend(
                school, reason="unpaid", message=LOCK_MESSAGE, by=SYSTEM, notify=False
            )
            subscription.status = Subscription.Status.LOCKED
            subscription.held = "lock"
            subscription.save(update_fields=["status", "held", "updated_at"])
            text = "Grace period ended — school locked"
            done = "lock"
        else:
            text = "Grace period ended — reminder sent"
        common.event(locked, "grace_ended", text)
        if done in {"read_only", "lock"}:
            common.audit(
                "school.read_only" if done == "read_only" else "school.locked",
                target=school,
                actor_label="Billing",
                summary=f"Grace period ended · {locked.number} · {rules.cedis(locked.balance)} due",
            )
        pk = locked.pk
        if done:
            common.after_commit(lambda: _after_grace(pk, done))
    return done


def _after_grace(invoice_pk: int, done: str) -> None:
    from ..tasks import notify_overdue, send_invoice_message

    send_invoice_message.delay(invoice_pk, "read_only" if done == "read_only" else "overdue")
    notify_overdue.delay(invoice_pk)


def release_if_settled(
    school,
    *,
    by=None,
    by_label: str = "",
    force: bool = False,
    today: date | None = None,
    request=None,
) -> bool:
    """Back to full access when nothing overdue is left, or straight away with force (the
    "Restore full access now" box on 02/14, which gives the unpaid invoices a new grace
    period so tomorrow's job doesn't take it away again)."""
    today = today or timezone.localdate()
    subscription = Subscription.objects.select_related("plan").filter(school_id=school.pk).first()
    if subscription is None or not subscription.held:
        return False
    with transaction.atomic(using="default"):
        subscription = (
            Subscription.objects.select_for_update().select_related("plan").get(pk=subscription.pk)
        )
        if not subscription.held:
            return False
        late = list(overdue(school, today).select_for_update())
        if late and not force:
            return False
        who = by.full_name if by else by_label
        new_grace = today + timedelta(days=max(subscription.plan.grace_days, 7))
        for invoice in late:
            invoice.grace_ends_on = new_grace
            invoice.grace_action_on = None
            invoice.save(update_fields=["grace_ends_on", "grace_action_on", "updated_at"])
            common.event(
                invoice,
                "grace_extended",
                f"Full access restored{f' by {who}' if who else ''} · pay by "
                f"{rules.day_month_year(new_grace)}",
                by=by,
            )
        current = School.objects.select_for_update().get(pk=school.pk)
        if subscription.held == "read_only" and current.status == statuses.READ_ONLY:
            current.status = statuses.ACTIVE
            current.save()
        elif (
            subscription.held == "lock"
            and current.status == statuses.SUSPENDED
            and current.suspension_reason == "unpaid"
        ):
            lifecycle.reactivate(current, by=SimpleNamespace(user=by))
        subscription.held = ""
        subscription.status = Subscription.Status.ACTIVE
        subscription.save(update_fields=["held", "status", "updated_at"])
        common.audit(
            "school.access_restored",
            target=current,
            actor=by,
            actor_label="" if by else (by_label or "Billing"),
            summary="Full access restored" + (" (payment still due)" if late else " · paid"),
            request=request,
        )
        pk = current.pk
        common.after_commit(lambda: _restored(pk))
    return True


def _restored(school_pk: int) -> None:
    from ..tasks import send_school_message

    send_school_message.delay(school_pk, "restored")

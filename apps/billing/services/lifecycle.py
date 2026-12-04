"""The daily billing run (Celery beat, 06:05): for every school, in this order —

1. a trial gets its GH₵ 0 row and its period; staff hear a week before it ends;
2. the next period's invoice is issued 14 days before renewal (or at once if that's past);
3. when the period is over, the subscription moves on to the invoiced one (switching plan
   if the school chose to) and a trial school becomes active;
4. reminders 14, 7 and 1 days before renewal;
5. after the grace period, the policy (read-only, lock, or a reminder);
6. anything paid or voided elsewhere gives full access back.

Each step is safe to repeat, so a missed or doubled run does no harm.
"""

import logging
from datetime import date

from django.db import transaction
from django.utils import timezone

from apps.tenancy import statuses
from apps.tenancy.models import Subscription

from .. import rules
from ..models import BillingPolicy, Invoice
from . import access, invoicing

logger = logging.getLogger(__name__)

MAX_CATCH_UP = 4  # periods moved on in one run (a school the job hasn't seen for a while)
TRIAL_WARNING_DAYS = 7


def subscriptions():
    return (
        Subscription.objects.select_related("school", "plan", "next_plan")
        .exclude(status=Subscription.Status.CANCELLED)
        .filter(school__database_status=statuses.DB_HEALTHY, school__deleted_at__isnull=True)
        .filter(
            school__status__in=[*statuses.SERVABLE, statuses.SUSPENDED],
        )
    )


def run(today: date | None = None) -> dict:
    today = today or timezone.localdate()
    totals = {
        "schools": 0,
        "issued": 0,
        "renewed": 0,
        "reminders": 0,
        "held": 0,
        "released": 0,
        "failed": 0,
    }
    for subscription in subscriptions().iterator():
        school = subscription.school
        # A school suspended by staff (not by billing) is left alone.
        if school.status == statuses.SUSPENDED and subscription.held != "lock":
            continue
        totals["schools"] += 1
        try:
            for key, value in process(subscription, today).items():
                totals[key] += value
        except Exception:  # one school's problem mustn't stop the others
            totals["failed"] += 1
            logger.exception("Billing run failed for school %s", school.pk)
    return totals


def process(subscription: Subscription, today: date) -> dict:
    done = {"issued": 0, "renewed": 0, "reminders": 0, "held": 0, "released": 0}
    _trial(subscription, today)

    # 2. The next period's invoice. If the school hasn't set up those terms yet, it waits
    # for the renewal date (step 3) rather than guessing the dates two weeks early.
    upcoming = invoicing.next_period(subscription, today=today)
    if (
        today >= rules.issue_on(upcoming)
        and not upcoming.estimated
        and not invoicing.open_period_invoice(subscription.school, upcoming.starts_on)
    ):
        invoicing.issue_period(subscription, upcoming, today=today)
        done["issued"] += 1

    # 3. Moving on to the next period.
    for _ in range(MAX_CATCH_UP):
        ends = subscription.renews_on
        if ends is not None and today <= ends:
            break
        if not _roll_over(subscription, today):
            break
        done["renewed"] += 1

    policy = BillingPolicy.current()
    unpaid = list(invoicing.unpaid().filter(school=subscription.school, kind=Invoice.Kind.PERIOD))
    # 4. Reminders before renewal.
    if policy.send_reminders:
        for invoice in unpaid:
            days = rules.reminder_due(
                due=invoice.due_on,
                issued_on=invoice.issued_on,
                today=today,
                sent=invoice.reminders_sent or [],
            )
            if days is not None:
                invoicing.remind(invoice, days_before=days, today=today)
                done["reminders"] += 1
    # 5. After the grace period.
    for invoice in unpaid:
        late = today > invoice.grace_ends_on and invoice.grace_action_on is None
        if late and access.apply_grace_policy(invoice, today=today) in {"read_only", "lock"}:
            done["held"] += 1
    # 6. Paid or voided elsewhere.
    if access.release_if_settled(subscription.school, by_label="Billing", today=today):
        done["released"] += 1
    return done


def _trial(subscription: Subscription, today: date) -> None:
    if subscription.status != Subscription.Status.TRIAL or not subscription.trial_ends_on:
        return
    invoicing.ensure_trial_invoice(subscription)
    if subscription.renews_on is None:
        subscription.period_starts_on = subscription.starts_on
        subscription.renews_on = subscription.trial_ends_on
        subscription.students_billed = 0
        subscription.save(
            update_fields=["period_starts_on", "renews_on", "students_billed", "updated_at"]
        )
    if 0 <= (subscription.trial_ends_on - today).days <= TRIAL_WARNING_DAYS:
        from ..tasks import notify_trial_ending

        transaction.on_commit(lambda: notify_trial_ending.delay(subscription.pk), using="default")


def _roll_over(subscription: Subscription, today: date) -> bool:
    """The current period is over (or a new school has none): move on to the next one."""
    period = invoicing.next_period(subscription, today=today)
    if period.starts_on > today:
        return False
    invoice = invoicing.issue_period(subscription, period, today=today)
    with transaction.atomic(using="default"):
        locked = (
            Subscription.objects.select_for_update()
            .select_related("school")
            .get(pk=subscription.pk)
        )
        if locked.renews_on and locked.renews_on >= invoice.period_starts_on:
            return False  # another run got here first
        locked.period_starts_on = invoice.period_starts_on
        locked.renews_on = invoice.period_ends_on
        locked.students_billed = invoice.students
        if invoice.plan_id and invoice.plan_id != locked.plan_id:
            locked.plan_id = invoice.plan_id
        locked.next_plan = None
        if locked.status == Subscription.Status.TRIAL:
            locked.status = Subscription.Status.ACTIVE
            school = locked.school
            if school.status == statuses.TRIAL:
                school.status = statuses.ACTIVE
                school.save()
        locked.save()
    subscription.refresh_from_db()
    return True

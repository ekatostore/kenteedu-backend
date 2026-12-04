"""The daily billing run against the test school: invoice two weeks before renewal,
reminders, moving to the next period, the grace period and read-only, restoring access, a
trial becoming active, and switching plan at renewal. Each day is passed in explicitly."""

from datetime import date
from decimal import Decimal

import pytest
from django.core import mail

from apps.audit.models import AuditEvent
from apps.billing.models import BillingPolicy, Invoice, Payment
from apps.billing.services import lifecycle, payments
from apps.billing.services.school import notice
from apps.messaging.sms import memory
from apps.tenancy import statuses
from apps.tenancy.models import Plan, School, Subscription

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])


def _sub(school) -> Subscription:
    return Subscription.objects.select_related("plan", "next_plan").get(school=school)


def _period_invoices(school):
    return Invoice.objects.filter(school=school, kind=Invoice.Kind.PERIOD).exclude(
        state=Invoice.State.VOID
    )


def test_next_term_is_invoiced_two_weeks_before_renewal(
    term_subscription, students, school, commits
):
    students(120)
    with commits():
        lifecycle.run(today=date(2026, 12, 3))
    assert not _period_invoices(school).exists()

    with commits():
        result = lifecycle.run(today=date(2026, 12, 4))
    assert result["issued"] == 1
    invoice = _period_invoices(school).get()
    assert invoice.number.startswith("KE-")
    assert invoice.period_label == "Term 2 · 2026/27"
    assert (invoice.period_starts_on, invoice.period_ends_on) == (
        date(2026, 12, 19),
        date(2027, 4, 9),
    )
    assert invoice.students == 120
    assert invoice.total == Decimal("3000.00")  # 120 × GH₵ 25
    assert invoice.due_on == date(2026, 12, 18)  # the renewal date
    assert invoice.grace_ends_on == date(2027, 1, 1)  # + 14 days
    assert [e.text for e in invoice.events.all()] == ["Invoice issued and emailed"]
    sent = mail.outbox[-1]
    assert sent.to == ["a.owusu@northbridge.edu.gh"]
    assert invoice.number in sent.subject
    assert sent.attachments[0][0] == f"{invoice.number}.pdf"
    assert sent.attachments[0][1][:5] == b"%PDF-"

    with commits():
        lifecycle.run(today=date(2026, 12, 4))  # twice: nothing new
    assert _period_invoices(school).count() == 1


def test_minimum_charge_per_invoice(term_subscription, students, school):
    students(30)  # 30 × GH₵ 25 = 750, below the GH₵ 2,500 minimum
    lifecycle.run(today=date(2026, 12, 4))
    invoice = _period_invoices(school).get()
    assert invoice.total == Decimal("2500.00")
    assert [line.kind for line in invoice.lines.all()] == ["plan", "minimum"]


def test_reminders_then_read_only_then_restored(
    term_subscription, students, school, commits, client_, member, sign_in
):
    students(120)
    lifecycle.run(today=date(2026, 12, 4))
    invoice = _period_invoices(school).get()

    with commits():
        assert lifecycle.run(today=date(2026, 12, 11))["reminders"] == 1
        assert lifecycle.run(today=date(2026, 12, 12))["reminders"] == 0
        assert lifecycle.run(today=date(2026, 12, 17))["reminders"] == 1
    invoice.refresh_from_db()
    assert sorted(invoice.reminders_sent) == [1, 7, 14]
    texts = [e.text for e in invoice.events.all()]
    assert texts[1:] == ["Reminder 1 (SMS & email)", "Reminder 2 (SMS & email)"]
    assert "renews tomorrow" in memory.outbox[-1].message

    # The period moves on even though it's unpaid; the grace period runs to 1 Jan.
    assert lifecycle.run(today=date(2026, 12, 19))["renewed"] == 1
    sub = _sub(school)
    assert (sub.period_starts_on, sub.renews_on) == (date(2026, 12, 19), date(2027, 4, 9))
    assert sub.students_billed == 120
    lifecycle.run(today=date(2027, 1, 1))
    assert School.objects.get(pk=school.pk).status == statuses.ACTIVE

    with commits():
        assert lifecycle.run(today=date(2027, 1, 2))["held"] == 1
    assert School.objects.get(pk=school.pk).status == statuses.READ_ONLY
    sub = _sub(school)
    assert sub.held == "read_only" and sub.status == Subscription.Status.READ_ONLY
    invoice.refresh_from_db()
    assert invoice.events.last().text == "Grace period ended — school set to read-only"
    assert AuditEvent.objects.using("default").filter(action="school.read_only").exists()
    assert "read-only" in mail.outbox[-1].subject or "read-only" in mail.outbox[-2].subject
    banner = notice(School.objects.get(pk=school.pk), today=date(2027, 1, 5))
    assert banner["message"] == (
        "Your Term plan ended on 18 Dec 2026 and the 14-day grace period is over."
    )

    # Read-only: changes are refused, renewing isn't.
    admin = sign_in(member("school_admin", two_step=""))
    refused = admin.patch("/api/v1/settings/general/", {"name": "X"}, format="json")
    assert refused.status_code == 403 and refused.json()["code"] == "school_read_only"
    assert admin.get("/api/v1/billing/").status_code == 200

    # Paying it all gives full access back.
    with commits():
        payments.record(
            invoice,
            amount=invoice.total,
            received_on=date(2027, 1, 5),
            method="bank",
            reference="GCB-TRF-88120917",
            today=date(2027, 1, 5),
        )
    assert School.objects.get(pk=school.pk).status == statuses.ACTIVE
    assert _sub(school).held == ""
    assert any("full access" in m.subject.lower() for m in mail.outbox)
    assert any("Receipt" in m.subject for m in mail.outbox)
    # The next run doesn't take it away again.
    lifecycle.run(today=date(2027, 1, 6))
    assert School.objects.get(pk=school.pk).status == statuses.ACTIVE


def test_lock_policy_suspends_and_payment_reactivates(term_subscription, students, school):
    policy = BillingPolicy.current()
    policy.after_grace = "lock"
    policy.save()
    students(10)
    lifecycle.run(today=date(2026, 12, 4))
    lifecycle.run(today=date(2026, 12, 19))
    lifecycle.run(today=date(2027, 1, 2))
    locked = School.objects.get(pk=school.pk)
    assert locked.status == statuses.SUSPENDED and locked.suspension_reason == "unpaid"
    invoice = _period_invoices(school).get()
    payments.record(
        invoice,
        amount=invoice.total,
        received_on=date(2027, 1, 3),
        method="momo",
        network="mtn",
        reference="MP270103.1234.A00001",
        today=date(2027, 1, 3),
    )
    back = School.objects.get(pk=school.pk)
    assert back.status == statuses.ACTIVE and back.suspension_reason == ""


def test_remind_only_policy_keeps_full_access(term_subscription, students, school):
    policy = BillingPolicy.current()
    policy.after_grace = "remind"
    policy.save()
    students(10)
    lifecycle.run(today=date(2026, 12, 4))
    lifecycle.run(today=date(2026, 12, 19))
    lifecycle.run(today=date(2027, 1, 2))
    assert School.objects.get(pk=school.pk).status == statuses.ACTIVE
    invoice = _period_invoices(school).get()
    assert invoice.events.last().text == "Grace period ended — reminder sent"


def test_restore_access_by_hand_extends_the_grace_period(term_subscription, students, school):
    students(120)
    lifecycle.run(today=date(2026, 12, 4))
    lifecycle.run(today=date(2026, 12, 19))
    lifecycle.run(today=date(2027, 1, 2))
    invoice = _period_invoices(school).get()
    payments.record(
        invoice,
        amount=Decimal("1000"),
        received_on=date(2027, 1, 2),
        method="cash",
        restore_access=True,
        today=date(2027, 1, 2),
    )
    assert School.objects.get(pk=school.pk).status == statuses.ACTIVE
    invoice.refresh_from_db()
    assert invoice.grace_action_on is None and invoice.grace_ends_on > date(2027, 1, 2)
    assert invoice.balance == Decimal("2000.00")


def test_trial_gets_a_row_then_an_invoice_then_becomes_active(school, calendar, students):
    students(40)
    School.objects.filter(pk=school.pk).update(status=statuses.TRIAL)
    sub = _sub(school)
    sub.status = Subscription.Status.TRIAL
    sub.starts_on = date(2026, 9, 1)
    sub.trial_ends_on = date(2026, 10, 1)
    sub.period_starts_on = sub.renews_on = None
    sub.save()

    lifecycle.run(today=date(2026, 9, 2))
    trial = Invoice.objects.get(school=school, kind=Invoice.Kind.TRIAL)
    assert trial.total == 0 and trial.period_label == "Trial"
    assert _sub(school).renews_on == date(2026, 10, 1)

    lifecycle.run(today=date(2026, 9, 17))  # 14 days before the trial ends
    first = _period_invoices(school).get()
    assert first.period_label == "Term 1 · 2026/27"
    assert (first.period_starts_on, first.period_ends_on) == (date(2026, 10, 2), date(2026, 12, 18))
    assert first.total == Decimal("2500.00")  # 40 × 25 = 1,000: the minimum applies

    lifecycle.run(today=date(2026, 10, 2))
    sub = _sub(school)
    assert sub.status == Subscription.Status.ACTIVE and sub.renews_on == date(2026, 12, 18)
    assert School.objects.get(pk=school.pk).status == statuses.ACTIVE


def test_switch_at_renewal_bills_the_yearly_plan(term_subscription, students, school):
    students(1248)
    sub = _sub(school)
    sub.next_plan = Plan.objects.get(code="yearly")
    sub.save()
    lifecycle.run(today=date(2026, 12, 4))
    invoice = _period_invoices(school).get()
    assert invoice.plan.code == "yearly"
    assert invoice.period_label == "Term 2 2026/27 – Term 1 2027/28"
    assert invoice.period_ends_on == date(2027, 12, 17)
    assert invoice.total == Decimal("81120.00")  # 1,248 × GH₵ 65 (09/08)
    lifecycle.run(today=date(2026, 12, 19))
    sub = _sub(school)
    assert sub.plan.code == "yearly" and sub.next_plan is None
    assert sub.renews_on == date(2027, 12, 17)


def test_no_invoice_before_the_terms_are_set_up(school, year, students):
    """Only Term 1 exists: Term 2's dates are unknown, so the invoice waits for renewal."""
    students(10)
    sub = _sub(school)
    sub.status = Subscription.Status.ACTIVE
    sub.trial_ends_on = None
    sub.period_starts_on, sub.renews_on = date(2026, 9, 8), date(2026, 12, 18)
    sub.save()
    lifecycle.run(today=date(2026, 12, 4))
    assert not _period_invoices(school).exists()
    lifecycle.run(today=date(2026, 12, 19))
    invoice = _period_invoices(school).get()
    assert invoice.period_estimated and invoice.period_label == "Next term"
    assert invoice.due_on == date(2026, 12, 19)


def test_reversing_a_payment(term_subscription, students, school):
    students(10)
    lifecycle.run(today=date(2026, 12, 4))
    invoice = _period_invoices(school).get()
    payment = payments.record(
        invoice,
        amount=invoice.total,
        received_on=date(2026, 12, 5),
        method="bank",
        reference="REF-1",
        today=date(2026, 12, 5),
    )
    payments.reverse(payment, reason="Bounced transfer", by=None)
    invoice.refresh_from_db()
    assert invoice.amount_paid == 0
    assert Payment.objects.get(pk=payment.pk).state == Payment.State.REVERSED
    # The reference can be used again once the first is reversed.
    payments.record(
        invoice,
        amount=invoice.total,
        received_on=date(2026, 12, 6),
        method="bank",
        reference="REF-1",
        today=date(2026, 12, 6),
    )

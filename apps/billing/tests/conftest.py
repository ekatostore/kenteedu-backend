"""Billing fixtures: the test school (northbridge) with a 2026/27 calendar and students, a
console client for billing staff, and Paystack played by FakeGateway.

Console requests run on the platform database (use_platform_database): the school fixture
otherwise keeps the whole test on the school's database.
"""

from datetime import date

import pytest
from django.test import TestCase
from rest_framework.test import APIClient

from apps.people.tests.conftest import *  # noqa: F403
from apps.tenancy.context import use_platform_database


@pytest.fixture(autouse=True)
def _fake_paystack():
    from apps.billing.paystack import FakeGateway

    FakeGateway.reset()
    yield
    FakeGateway.reset()


class ConsoleClient(APIClient):
    """The console's address, the platform database, and its queued jobs run."""

    def request(self, **kwargs):
        with (
            use_platform_database(),
            TestCase.captureOnCommitCallbacks(using="default", execute=True),
        ):
            return super().request(**kwargs)


class PlatformClient(ConsoleClient):
    """Paystack's webhook calls: the platform's address, nobody signed in."""


@pytest.fixture
def billing_console(make_staff):
    """billing_console("billing") → (ConsoleClient signed in, StaffAccount)."""
    from apps.console.testing import console_login

    def build(role="billing"):
        with use_platform_database():
            account = make_staff(role)
            client = ConsoleClient()
            console_login(client, account)
        return client, account

    return build


@pytest.fixture
def commits():
    """with commits(): ... runs the platform database's on-commit jobs (billing emails)."""
    return lambda: TestCase.captureOnCommitCallbacks(using="default", execute=True)


@pytest.fixture
def calendar(year):
    """Terms 2 and 3 of 2026/27 and Term 1 of 2027/28, so whole periods are known."""
    from apps.academics.models import AcademicYear

    year.terms.create(
        number=2, name="Term 2", starts_on=date(2027, 1, 12), ends_on=date(2027, 4, 9)
    )
    year.terms.create(
        number=3, name="Term 3", starts_on=date(2027, 4, 27), ends_on=date(2027, 7, 23)
    )
    following = AcademicYear.objects.create(
        name="2027/2028", starts_on=date(2027, 9, 7), ends_on=date(2028, 7, 21), status="draft"
    )
    following.terms.create(
        number=1, name="Term 1", starts_on=date(2027, 9, 7), ends_on=date(2027, 12, 17)
    )
    return year


@pytest.fixture
def students(year):
    """students(n) → n active students."""
    from apps.people.models import Student

    def build(n: int):
        return Student.objects.bulk_create(
            Student(
                admission_number=f"NB-2026-{i:04d}",
                first_name=f"Pupil{i}",
                last_name="Mensah",
                gender="female" if i % 2 else "male",
                admission_date=date(2026, 9, 1),
            )
            for i in range(n)
        )

    return build


@pytest.fixture
def term_subscription(school, calendar):
    """Northbridge on the Term plan, in Term 1 2026/27 (8 Sep – 18 Dec), paid up."""
    from apps.tenancy.models import Plan, Subscription

    sub = Subscription.objects.get(school=school)
    sub.plan = Plan.objects.get(code="term")
    sub.status = Subscription.Status.ACTIVE
    sub.starts_on = date(2026, 9, 1)
    sub.trial_ends_on = None
    sub.period_starts_on = date(2026, 9, 8)
    sub.renews_on = date(2026, 12, 18)
    sub.save()
    return sub

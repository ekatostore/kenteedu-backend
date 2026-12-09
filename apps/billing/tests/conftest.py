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
    def request(self, **kwargs):
        with (
            use_platform_database(),
            TestCase.captureOnCommitCallbacks(using="default", execute=True),
        ):
            return super().request(**kwargs)


class PlatformClient(ConsoleClient):
    pass


@pytest.fixture
def billing_console(make_staff):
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
    return lambda: TestCase.captureOnCommitCallbacks(using="default", execute=True)


@pytest.fixture
def calendar(year):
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

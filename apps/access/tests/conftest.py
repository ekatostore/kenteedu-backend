"""Fixtures for the school API: a school served at northbridge.example.test whose database
is the test school database (settings.TEST_SCHOOL_PK)."""

import re

import pytest
from django.conf import settings
from django.test import TestCase
from rest_framework.test import APIClient

ALIAS = f"school_{settings.TEST_SCHOOL_PK}"
HOST = "northbridge.example.test"
PASSWORD = "Northbridge#2026"


class SchoolClient(APIClient):
    """Talks to the school's address and runs the jobs a request queues (SMS, email)."""

    def __init__(self, **defaults):
        super().__init__(HTTP_HOST=HOST, **defaults)

    def request(self, **kwargs):
        with TestCase.captureOnCommitCallbacks(using=ALIAS, execute=True):
            return super().request(**kwargs)


@pytest.fixture
def school():
    """The school (platform database) with its roles seeded (school database). The whole
    test runs inside the school database, like a request does."""
    from apps.access.models import Role
    from apps.tenancy import statuses
    from apps.tenancy.context import use_school_database
    from apps.tenancy.models import DatabaseServer, Plan, School, Subscription

    Plan.ensure_defaults()
    record = School.objects.create(
        pk=settings.TEST_SCHOOL_PK,
        name="Northbridge Academy",
        slug="northbridge",
        official_email="office@northbridge.test",
        phone="+233302000000",
        admin_name="Ama Owusu",
        admin_email="a.owusu@northbridge.edu.gh",
        database_name="tenant_northbridge",
        database_server=DatabaseServer.default(),
        status=statuses.ACTIVE,
        database_status=statuses.DB_HEALTHY,
        allowed_modules=["fees", "library"],
    )
    from django.utils import timezone

    Subscription.objects.create(
        school=record,
        plan=Plan.objects.get(code="term"),
        status=Subscription.Status.TRIAL,
        estimated_students=350,
        starts_on=timezone.localdate(),
        trial_ends_on=timezone.localdate() + timezone.timedelta(days=14),
    )
    with use_school_database(ALIAS):
        Role.ensure_defaults()
        yield record


@pytest.fixture
def client_():
    return SchoolClient()


_AUTO = object()


@pytest.fixture
def member(school):
    """member("teacher", phone=...) → an active SchoolAccount with a password. It gets an
    email address unless you pass email=None (a phone-only parent, say)."""
    from apps.access.models import Role, SchoolAccount
    from apps.accounts.models import User

    counter = {"n": 0}

    def build(
        role="teacher",
        *,
        email=_AUTO,
        phone=None,
        name=None,
        password=PASSWORD,
        status="active",
        two_step="",
    ):
        counter["n"] += 1
        if email is _AUTO:
            email = f"person{counter['n']}@northbridge.edu.gh"
        user = User.objects.create_user(
            email, password, full_name=name or f"Person {counter['n']}", phone=phone
        )
        return SchoolAccount.objects.create(
            user=user, role=Role.objects.get(key=role), status=status, two_step_method=two_step
        )

    return build


def last_code(outbox) -> str:
    return re.search(r"\b(\d{6})\b", outbox[-1].message).group(1)


@pytest.fixture
def sign_in(sms_outbox):
    """sign_in(account) → a SchoolClient signed in as them (through two-step if needed)."""

    def go(account, *, password=PASSWORD):
        client = SchoolClient()
        identifier = account.user.email or account.user.phone
        response = client.post(
            "/api/v1/auth/sign-in/",
            {"identifier": identifier, "password": password},
            format="json",
        )
        assert response.status_code == 200, response.json()
        if response.json()["status"] == "two_step_required":
            response = client.post(
                "/api/v1/auth/two-step/verify/", {"code": last_code(sms_outbox)}, format="json"
            )
            assert response.json()["status"] == "signed_in", response.json()
        return client

    return go

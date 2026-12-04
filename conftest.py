"""Shared pytest fixtures."""

import pytest

from apps.core.testing import next_working_day


@pytest.fixture(autouse=True)
def _clean_slate(settings):
    """Every test starts with empty rate-limit counters and an empty SMS outbox."""
    from django.core.cache import cache

    from apps.messaging.sms import memory

    cache.clear()
    memory.outbox.clear()
    yield
    memory.outbox.clear()


@pytest.fixture
def api_client():
    from rest_framework.test import APIClient

    return APIClient()


@pytest.fixture
def sms_outbox():
    from apps.messaging.sms import memory

    return memory.outbox


@pytest.fixture
def join_payload():
    """A valid body for POST /api/v1/onboarding/requests/, as the website sends it."""

    def build(**overrides):
        payload = {
            "school": {
                "name": "Northbridge International School",
                "type": "basic-jhs",
                "region": "Greater Accra",
                "city": "East Legon",
                "student_band": "200-499",
                "campuses": "1",
                "website": "northbridge.edu.gh",
            },
            "contact": {
                "full_name": "Ama Owusu",
                "role": "head",
                "phone": "024 412 3456",
                "email": "Ama.Owusu@Northbridge.edu.gh",
                "whatsapp_ok": True,
            },
            "needs": {
                "plan": "term",
                "optional_modules": ["fees", "transport"],
                "current_system": "paper-excel",
                "start_term": None,
            },
            "call": {
                "method": "phone",
                "preferred_date": next_working_day().isoformat(),
                "preferred_time": "morning",
                "notes": None,
            },
            "consent": True,
            "meta": {"honeypot": "", "elapsed_ms": 95_000},
        }
        for path, value in overrides.items():
            target = payload
            *parents, leaf = path.split("__")
            for key in parents:
                target = target[key]
            if value is ...:
                target.pop(leaf, None)
            else:
                target[leaf] = value
        return payload

    return build


# --- platform console -------------------------------------------------------------------


@pytest.fixture
def make_staff(db):
    """make_staff("developer", email="kwame@kenteedu.test") → a StaffAccount with 2-step on."""
    from django.utils import timezone

    from apps.accounts.models import User
    from apps.console import totp
    from apps.console.models import StaffAccount

    counter = {"n": 0}

    def build(
        role="super_admin",
        *,
        email=None,
        name=None,
        password="a-long-password-123",
        two_step=True,
        phone=None,
    ):
        counter["n"] += 1
        email = email or f"staff{counter['n']}@kenteedu.test"
        user = User.objects.create_user(
            email, password, full_name=name or f"Staff Member {counter['n']}", phone=phone
        )
        return StaffAccount.objects.create(
            user=user,
            role=role,
            totp_secret=totp.new_secret() if two_step else "",
            totp_confirmed_at=timezone.now() if two_step else None,
        )

    return build


@pytest.fixture
def console(make_staff):
    """console("support") → (APIClient signed in, account)."""
    from rest_framework.test import APIClient

    from apps.console.testing import console_login

    def build(role="super_admin", **kwargs):
        account = make_staff(role, **kwargs)
        client = APIClient()
        console_login(client, account)
        return client, account

    return build

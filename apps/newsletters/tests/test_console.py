"""KenteEdu's newsletters to school admins (the console, platform database)."""

import pytest
from django.core import mail
from django.core.cache import cache

from apps.billing.tests.conftest import ConsoleClient
from apps.newsletters.models import Newsletter, NewsletterRecipient
from apps.tenancy.context import use_platform_database

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])

API = "/api/v1/console/newsletters"


@pytest.fixture
def console(make_staff):
    from apps.console.testing import console_login

    def build(role="super_admin"):
        client = ConsoleClient()
        # Console staff live in the platform database (signing in saves their last login).
        with use_platform_database():
            account = make_staff(role)
            console_login(client, account)
        return client

    return build


def test_kenteedu_writes_to_school_admins(school, member, console):
    cache.clear()
    mail.outbox.clear()
    admin = member("school_admin", name="Ama Owusu", email="ama@northbridge.edu.gh")
    member("teacher", email="teacher@northbridge.edu.gh")
    staff = console()

    options = staff.get(f"{API}/options/").json()
    assert [s["name"] for s in options["schools"]] == ["Northbridge Academy"]
    body = {
        "title": "December update",
        "subject": "What’s new in KenteEdu",
        "blocks": [{"type": "text", "text": "Timetable PDFs and live chat are here."}],
        "audience": {"statuses": ["active"], "official_email": True},
    }
    draft = staff.post(f"{API}/", body, format="json").json()
    assert draft["audience_tags"] == ["Active"]
    estimate = staff.post(f"{API}/estimate/", {"audience": body["audience"]}, format="json").json()
    assert estimate == {"people": 2, "unsubscribed": 0, "parents": 0, "staff": 0, "schools": 1}

    staff.post(f"{API}/{draft['id']}/send/")
    with use_platform_database():
        newsletter = Newsletter.objects.get(public_id=draft["id"])
        assert newsletter.status == "sent"
        people = {r.email: r for r in NewsletterRecipient.objects.filter(newsletter=newsletter)}
    assert set(people) == {admin.user.email, "office@northbridge.test"}
    assert people[admin.user.email].label == "Northbridge Academy"
    copy = next(m for m in mail.outbox if m.to == [admin.user.email])
    assert copy.from_email == "KenteEdu <news@news.example.test>"
    assert "you look after Northbridge Academy on KenteEdu" in copy.body
    # The school's own newsletters are a separate list.
    assert not Newsletter.objects.exists()  # (the school's database)


def test_who_may_write(console):
    billing = console("billing")
    assert billing.get(f"{API}/").status_code == 200
    assert billing.post(f"{API}/", {"title": "x"}, format="json").status_code == 403
    support = console("support")
    assert support.post(f"{API}/", {"title": "x"}, format="json").status_code == 201

"""The demo school (seed_demo): a small one built in the test school's database, and the
guard that keeps its made-up people from getting real SMS and email."""

from datetime import date

import pytest
from django.core import mail

from apps.messaging import demo as fake
from apps.messaging.services import send_email, send_sms

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])


def test_a_small_demo_school(school, sms_outbox):
    from apps.access.models import SchoolAccount
    from apps.attendance.models import Register
    from apps.fees.models import Invoice, Payment
    from apps.people.models import Guardian, Student
    from apps.school import demo
    from apps.school.models import SetupProgress
    from apps.timetable.models import Timetable

    sms_outbox.clear()
    built = demo.build(school, students=40, password="Demo#pass2026", today=date(2026, 11, 20))
    assert built.counts["classes"] == 28  # Ghana Basic: KG 1 – JHS 3
    assert 30 <= built.counts["students"] == Student.objects.count() <= 60
    assert Register.objects.filter(status="submitted").count() == built.counts["registers"] > 0
    assert Timetable.objects.filter(status="published").exists()
    assert Invoice.objects.count() == built.counts["invoices"] > 0
    assert Payment.objects.count() == built.counts["payments"] > 0
    assert built.counts["scores"] > 0
    assert SetupProgress.load().launched
    head = SchoolAccount.objects.get(user__email=built.admin_email)
    assert head.role.key == "school_admin" and head.status == "active"
    assert head.user.check_password("Demo#pass2026")
    # No phone on the sign-in: a two-step code texted to a made-up number would never
    # arrive, and the head could not sign in.
    assert head.user.phone is None
    from apps.access.services.signin import needs_two_step

    assert needs_two_step(head) is False
    # Every phone and address is a made-up one.
    assert all(fake.is_demo_phone(g.phone) for g in Guardian.objects.all())
    assert all(
        fake.is_demo_email(e)
        for e in Guardian.objects.exclude(email="").values_list("email", flat=True)
    )
    assert not sms_outbox  # nothing was sent while building
    assert built.logins[0][0] == "Head of School (School Admin)"


def test_made_up_people_never_get_messages(school, sms_outbox):
    sms_outbox.clear()
    mail.outbox.clear()
    send_sms(to=[f"{fake.DEMO_PHONE_PREFIX}0001"], message="Hi", purpose="t", idempotency_key="d1")
    assert not sms_outbox
    send_sms(
        to=[f"{fake.DEMO_PHONE_PREFIX}0002", "+233244000111"],
        message="Hi",
        purpose="t",
        idempotency_key="d2",
    )
    assert sms_outbox[-1].recipients == ["+233244000111"]
    send_email(
        to=["ama@example.com"],
        template="school_message",
        context={"subject": "Hi", "text": "Hi", "school_name": "X"},
        purpose="t",
        idempotency_key="d3",
    )
    assert not mail.outbox

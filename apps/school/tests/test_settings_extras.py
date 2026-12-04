"""Settings → Audit log (09/05), Recycle bin (09/06) and Integrations (09/12)."""

from datetime import date, timedelta

import pytest
from django.core.cache import cache
from django.utils import timezone

from apps.academics.models import Department, GradeLevel, SchoolClass
from apps.academics.services import structure
from apps.audit.models import AuditEvent
from apps.messaging.models import MessageLog
from apps.people.models import Enrollment, Student
from apps.people.tests.conftest import classes, year  # noqa: F401
from apps.school.services import recycle_bin

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])

API = "/api/v1/settings"


@pytest.fixture
def admin_account(member):
    return member("school_admin", name="Ama Owusu", phone="+233244000111")


@pytest.fixture
def admin(admin_account, sign_in):
    return sign_in(admin_account)


# --- audit log ---------------------------------------------------------------------------------


def test_the_audit_log_lists_filters_and_masks_addresses(admin, admin_account, member):
    teacher = member("teacher", name="Kofi Mensah")
    AuditEvent.objects.create(
        action="fees.payment_recorded",
        actor=admin_account.user,
        target_label="RCT-2026-0001",
        summary="GHS 500.00 for Efua Boateng",
        ip_address="102.176.65.12",
    )
    AuditEvent.objects.create(action="exams.sheet_submitted", actor=teacher.user, summary="Maths")
    AuditEvent.objects.create(action="audit.retention", actor_label="System", summary="Moved")

    response = admin.get(f"{API}/audit-log/")
    assert response.status_code == 200, response.json()
    body = response.json()
    assert body["kept_for_years"] == 7
    assert {"key": "fees", "label": "Fees"} in body["categories"]
    assert "databases" not in [c["key"] for c in body["categories"]]
    payment = next(e for e in body["results"] if e["action"] == "fees.payment_recorded")
    assert payment["who"] == "Ama Owusu"
    assert payment["role"] == "School Admin"
    assert payment["action_label"] == "Recorded payment"
    assert payment["category"] == "fees"
    assert payment["target_label"] == "RCT-2026-0001"
    assert payment["ip"] == "102.176.x.x"

    fees = admin.get(f"{API}/audit-log/", {"category": "fees"}).json()["results"]
    assert [e["action"] for e in fees] == ["fees.payment_recorded"]
    theirs = admin.get(f"{API}/audit-log/", {"who": str(teacher.public_id)}).json()["results"]
    assert [e["action"] for e in theirs] == ["exams.sheet_submitted"]
    system = admin.get(f"{API}/audit-log/", {"who": "system"}).json()["results"]
    assert "Moved" in [e["summary"] for e in system]
    assert "Ama Owusu" not in [e["who"] for e in system]
    found = admin.get(f"{API}/audit-log/", {"q": "efua"}).json()["results"]
    assert len(found) == 1
    assert admin.get(f"{API}/audit-log/", {"who": "nobody"}).json()["results"] == []
    assert admin.get(f"{API}/audit-log/", {"category": "databases"}).status_code == 400
    today = timezone.localdate().isoformat()
    assert admin.get(f"{API}/audit-log/", {"since": today, "until": today}).json()["count"] >= 3
    assert admin.get(f"{API}/audit-log/", {"since": "soon"}).status_code == 400

    people = admin.get(f"{API}/audit-log/people/").json()["results"]
    assert {"id": str(teacher.public_id), "name": "Kofi Mensah", "role": "Teacher"} in people


def test_exporting_the_audit_log(admin):
    AuditEvent.objects.create(action="school.profile_updated", summary="Changed the motto")
    response = admin.get(f"{API}/audit-log/export/", {"category": "settings"})
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/csv")
    text = response.content.decode("utf-8-sig")
    assert text.splitlines()[0] == "When,User,Role,Action,Record,Details,IP address"
    assert "Changed the motto" in text
    assert AuditEvent.objects.filter(action="audit_log.exported").exists()


def test_only_people_with_the_audit_log_permission(member, sign_in):
    teacher = sign_in(member("teacher"))
    assert teacher.get(f"{API}/audit-log/").status_code == 403
    assert teacher.get(f"{API}/audit-log/export/").status_code == 403


# --- recycle bin -------------------------------------------------------------------------------


def _ids(client, **query):
    return {i["id"]: i for i in client.get(f"{API}/recycle-bin/", query).json()["results"]}


def test_a_level_comes_back_with_its_classes(admin, admin_account, classes):  # noqa: F811
    by = admin_account.user
    jhs = GradeLevel.objects.get(name="JHS 1")
    structure.delete_level(jhs, by=by)
    p5b = classes["Primary 5B"]
    structure.delete_class(p5b, by=by)
    SchoolClass.all_objects.filter(pk=p5b.pk).update(deleted_at=timezone.now() - timedelta(hours=1))

    response = admin.get(f"{API}/recycle-bin/")
    assert response.status_code == 200, response.json()
    body = response.json()
    assert body["keep_days"] == 30
    items = {i["id"]: i for i in body["results"]}
    level_id, class_id = f"grade_level:{jhs.public_id}", f"class:{p5b.public_id}"
    assert set(items) == {level_id, class_id}  # JHS 1A comes back with its level
    assert items[level_id]["linked"] == 1
    assert items[level_id]["deleted_by"] == "Ama Owusu"
    assert items[level_id]["days_left"] == 29
    assert items[class_id]["detail"] == "Primary 5"
    assert items[class_id]["type_label"] == "Class"
    counts = {t["key"]: t["count"] for t in body["types"]}
    assert counts["grade_level"] == 1 and counts["class"] == 1 and counts["discount"] == 0
    assert set(_ids(admin, type="class")) == {class_id}
    assert set(_ids(admin, q="jhs")) == {level_id}
    assert admin.get(f"{API}/recycle-bin/", {"type": "books"}).status_code == 400

    restored = admin.post(f"{API}/recycle-bin/restore/", {"items": [level_id]}, format="json")
    assert restored.json() == {"restored": [level_id], "failed": []}
    assert SchoolClass.objects.filter(level=jhs, section="A").exists()
    assert AuditEvent.objects.get(action="recycle_bin.restored").summary == (
        "Grade level: JHS 1 (and 1 linked record)"
    )

    # A class whose level is gone waits for the level.
    structure.delete_level(GradeLevel.objects.get(name="Primary 5"), by=by)
    blocked = admin.post(f"{API}/recycle-bin/restore/", {"items": [class_id]}, format="json")
    assert blocked.json()["failed"] == [
        {"id": class_id, "message": "Restore its grade level, Primary 5, first."}
    ]


def test_restoring_over_a_name_in_use(admin, admin_account, school):
    science = Department.objects.create(name="Science")
    structure.delete_department(science, by=admin_account.user)
    Department.objects.create(name="Science")
    item = f"department:{science.public_id}"
    outcome = admin.post(f"{API}/recycle-bin/restore/", {"items": [item]}, format="json").json()
    assert outcome["restored"] == []
    assert "already exists" in outcome["failed"][0]["message"]
    gone = admin.post(
        f"{API}/recycle-bin/restore/", {"items": ["department:nope", "books:1"]}, format="json"
    ).json()
    assert [f["id"] for f in gone["failed"]] == ["department:nope", "books:1"]


def test_deleting_for_good(admin, admin_account, classes, year):  # noqa: F811
    by = admin_account.user
    arts = Department.objects.create(name="Arts")
    structure.delete_department(arts, by=by)
    # A class with a student's history can't go for good (deleted here behind the API's back).
    jhs = classes["JHS 1A"]
    student = Student.objects.create(
        admission_number="NB-2024-001",
        first_name="Efua",
        last_name="Boateng",
        gender="female",
        date_of_birth=date(2014, 3, 2),
        admission_date=year.starts_on,
    )
    Enrollment.objects.create(
        student=student, year=year, school_class=jhs, enrolled_on=year.starts_on
    )
    jhs.delete(by=by)

    items = [f"department:{arts.public_id}", f"class:{jhs.public_id}"]
    outcome = admin.post(f"{API}/recycle-bin/purge/", {"items": items}, format="json").json()
    assert outcome["deleted"] == [items[0]]
    assert outcome["failed"][0]["id"] == items[1]
    assert "still use" in outcome["failed"][0]["message"]
    assert not Department.all_objects.filter(pk=arts.pk).exists()
    event = AuditEvent.objects.get(action="recycle_bin.purged")
    assert event.target_label == "Arts" and event.summary == "Department: Arts"


def test_the_daily_job_empties_what_is_30_days_old(admin_account, school):
    old, recent = Department.objects.create(name="Old"), Department.objects.create(name="New")
    for department in (old, recent):
        structure.delete_department(department, by=admin_account.user)
    Department.all_objects.filter(pk=old.pk).update(deleted_at=timezone.now() - timedelta(days=31))
    assert recycle_bin.empty_old() == 1
    assert not Department.all_objects.filter(pk=old.pk).exists()
    assert Department.all_objects.filter(pk=recent.pk).exists()
    assert AuditEvent.objects.get(action="recycle_bin.purged").actor_label == "System"


def test_the_recycle_bin_is_for_whole_school_administrators(member, sign_in):
    teacher = sign_in(member("teacher"))
    assert teacher.get(f"{API}/recycle-bin/").status_code == 403
    accountant = sign_in(member("accountant"))
    assert accountant.post(f"{API}/recycle-bin/restore/", {"items": ["x:1"]}).status_code == 403


# --- integrations ------------------------------------------------------------------------------


def test_integrations_report_how_messages_go_out(admin, settings):
    settings.ARKESEL_SENDER_ID = "NORTHBRIDGE"
    before = admin.get(f"{API}/integrations/").json()["sms"]["sent_this_month"]  # sign-in codes
    MessageLog.objects.create(
        channel="sms",
        purpose="announcement",
        idempotency_key="a1",
        recipients=["+233244000001", "+233244000002"],
        sms_parts=2,
        status="sent",
        sent_at=timezone.now(),
    )
    response = admin.get(f"{API}/integrations/")
    assert response.status_code == 200, response.json()
    body = response.json()
    assert body["sms"]["provider"] == "Arkesel"
    assert body["sms"]["sender_id"] == "NORTHBRIDGE"
    assert body["sms"]["connected"] is False  # the tests' memory backend
    assert body["sms"]["sent_this_month"] == before + 4
    assert body["sms"]["test_phone"] == "+233244000111"
    assert body["email"]["provider"] == "Resend"
    assert body["payments"]["available"] is True  # the tests' pretend Paystack
    assert body["payments"]["enabled"] is False  # until a School Admin sets the account
    assert body["payments"]["settlement"] is None
    assert [s["key"] for s in body["sign_in"]] == ["google", "microsoft"]


def test_sending_a_test_sms(admin, sms_outbox):
    cache.clear()
    response = admin.post(f"{API}/integrations/test-sms/", {"phone": "024 123 4567"}, format="json")
    assert response.status_code == 202, response.json()
    assert response.json() == {"sent_to": "+233241234567"}
    assert sms_outbox[-1].recipients == ["+233241234567"]
    assert "Your SMS sender is working" in sms_outbox[-1].message
    again = admin.post(f"{API}/integrations/test-sms/", {}, format="json")
    assert again.status_code == 429
    assert AuditEvent.objects.filter(action="integrations.test_sms_sent").count() == 1
    cache.clear()
    bad = admin.post(f"{API}/integrations/test-sms/", {"phone": "12"}, format="json")
    assert bad.status_code == 400

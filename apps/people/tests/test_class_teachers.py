"""Class teachers and subject teachers (Ghana's practice): a teacher sees only the classes
they lead or teach in; the class page says what they may do there."""

import pytest

from apps.academics.models import ClassSubject, Subject
from apps.people.models import Staff

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])

API = "/api/v1/academics/classes"


@pytest.fixture
def kofi(member, classes):
    """Class teacher of Primary 5A (and, short of staff, of Primary 5B too); teaches Maths in
    JHS 1A."""
    account = member("teacher", name="Kofi Mensah")
    staff = Staff.objects.create(
        staff_id="ST-010",
        first_name="Kofi",
        last_name="Mensah",
        phone="+233244000010",
        account=account,
    )
    for name in ("Primary 5A", "Primary 5B"):
        classes[name].class_teacher = account
        classes[name].save()
    maths = Subject.objects.create(code="MATH", name="Mathematics")
    ClassSubject.objects.create(school_class=classes["JHS 1A"], subject=maths, teacher=staff)
    return account


def test_teachers_see_only_their_classes(kofi, classes, member, sign_in):
    client = sign_in(kofi)
    names = sorted(c["name"] for c in client.get(f"{API}/").json()["results"])
    assert names == ["JHS 1A", "Primary 5A", "Primary 5B"]

    led = client.get(f"{API}/{classes['Primary 5A'].public_id}/").json()["access"]
    assert led == {
        "class_teacher": True,
        "subjects_taught": [],
        "attendance": True,
        "results": True,
    }
    taught = client.get(f"{API}/{classes['JHS 1A'].public_id}/").json()["access"]
    assert taught == {
        "class_teacher": False,
        "subjects_taught": ["Mathematics"],
        "attendance": False,
        "results": False,
    }

    # A teacher with no classes sees none; the admin sees every class.
    stranger = sign_in(member("teacher", name="Esi Badu"))
    assert stranger.get(f"{API}/").json()["results"] == []
    assert stranger.get(f"{API}/{classes['JHS 1A'].public_id}/").status_code == 404
    admin = sign_in(member("school_admin", name="Ama Owusu"))
    assert len(admin.get(f"{API}/").json()["results"]) == 3
    assert admin.get(f"{API}/{classes['JHS 1A'].public_id}/").json()["access"]["attendance"]


def test_my_classes_lists_only_a_teachers_classes_and_levels(kofi, classes, member, sign_in):
    """A class teacher of Primary 5 isn't shown KG 2 or other levels on "My classes"."""
    from apps.academics.models import GradeLevel

    GradeLevel.objects.create(name="KG 2", group="kindergarten", position=2)
    client = sign_in(kofi)
    listed = client.get(f"{API}/").json()
    mine = {row["name"]: row["mine"] for row in listed["results"]}
    assert mine == {
        "Primary 5A": {"class_teacher": True, "subjects": []},
        "Primary 5B": {"class_teacher": True, "subjects": []},
        "JHS 1A": {"class_teacher": False, "subjects": ["Mathematics"]},
    }
    assert listed["summary"]["classes"] == 3 and listed["summary"]["grade_levels"] == 2

    levels = client.get("/api/v1/academics/levels/").json()
    assert [(lv["name"], [c["name"] for c in lv["classes"]]) for lv in levels["levels"]] == [
        ("Primary 5", ["Primary 5A", "Primary 5B"]),
        ("JHS 1", ["JHS 1A"]),
    ]

    admin = sign_in(member("school_admin", name="Ama Owusu"))
    everything = admin.get("/api/v1/academics/levels/").json()["levels"]
    assert [lv["name"] for lv in everything] == ["Primary 5", "JHS 1", "KG 2"]
    assert "mine" not in admin.get(f"{API}/").json()["results"][0]

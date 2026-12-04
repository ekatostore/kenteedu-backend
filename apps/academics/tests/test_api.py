from datetime import date

import pytest

from apps.academics.models import AcademicYear, GradeLevel, SchoolClass
from apps.academics.services import years

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])

BASE = "/api/v1/academics"


@pytest.fixture
def admin(member, sign_in):
    return sign_in(member("school_admin", name="Ama Owusu"))


def _year(name="2026/2027", start="2026-09-08", end="2027-07-23", **extra):
    return {
        "name": name,
        "starts_on": start,
        "ends_on": end,
        "terms": [
            {"starts_on": start, "ends_on": "2026-12-18"},
            {"starts_on": "2027-01-12", "ends_on": "2027-04-02"},
            {"starts_on": "2027-04-27", "ends_on": end},
        ],
        **extra,
    }


# --- years and terms ---------------------------------------------------------------------------


def test_years_and_the_current_one(admin):
    first = admin.post(f"{BASE}/years/", _year(), format="json")
    assert first.status_code == 201, first.json()
    assert first.json()["status"] == "current"  # the first year becomes current
    assert first.json()["structure"] == "3 terms"
    assert admin.post(f"{BASE}/years/", _year(), format="json").json()["code"] == "year_exists"

    nxt = admin.post(
        f"{BASE}/years/",
        {
            **_year("2027/2028", "2027-09-07", "2028-07-21"),
            "terms": [{"starts_on": "2027-09-07", "ends_on": "2027-12-17"}],
        },
        format="json",
    ).json()
    assert nxt["status"] == "draft"
    made = admin.post(f"{BASE}/years/{nxt['id']}/make-current/").json()
    assert made["status"] == "current"
    statuses = {y["name"]: y["status"] for y in admin.get(f"{BASE}/years/").json()}
    assert statuses == {"2027/2028": "current", "2026/2027": "closed"}
    closed = admin.put(f"{BASE}/years/{first.json()['id']}/", _year(), format="json")
    assert closed.status_code == 403 and closed.json()["code"] == "year_closed"


def test_editing_terms_keeps_term_ids(admin):
    created = admin.post(f"{BASE}/years/", _year(), format="json").json()
    term_1 = created["terms"][0]["id"]
    changed = _year()
    changed["terms"] = changed["terms"][:2]
    changed["terms"][1]["ends_on"] = "2027-07-23"
    body = admin.put(f"{BASE}/years/{created['id']}/", changed, format="json").json()
    assert body["terms"][0]["id"] == term_1
    assert len(body["terms"]) == 2


def test_calendar(school):
    year = AcademicYear.objects.create(
        name="2026/2027", starts_on=date(2026, 9, 8), ends_on=date(2027, 7, 23), status="current"
    )
    year.terms.create(
        number=1,
        name="Term 1",
        starts_on=date(2026, 9, 8),
        ends_on=date(2026, 12, 18),
        break_starts_on=date(2026, 10, 26),
        break_ends_on=date(2026, 10, 30),
    )
    year.terms.create(
        number=2, name="Term 2", starts_on=date(2027, 1, 12), ends_on=date(2027, 4, 2)
    )
    during = years.calendar(date(2026, 11, 26))
    assert during["label"] == "2026/27 · Term 1 · Week 12"
    assert during["in_term"] is True and during["on_mid_term_break"] is False
    assert years.calendar(date(2026, 10, 27))["on_mid_term_break"] is True
    holiday = years.calendar(date(2026, 12, 25))
    assert holiday["label"] == "2026/27 · Term 2" and holiday["in_term"] is False


# --- grading scales ----------------------------------------------------------------------------


def _scale(**overrides):
    return {
        "name": "GES Basic (1 – 6)",
        "class_score_weight": 30,
        "exam_weight": 70,
        "bands": [
            {
                "grade": "1",
                "low": 80,
                "high": 100,
                "interpretation": "Highest",
                "remark": "Excellent",
            },
            {"grade": "2", "low": 0, "high": 79, "interpretation": "Lower", "remark": "Pass"},
        ],
        **overrides,
    }


def test_scales(admin):
    presets = admin.get(f"{BASE}/grading/presets/").json()["presets"]
    assert [p["template"] for p in presets] == ["ges_basic", "kg_descriptive", "waec"]

    created = admin.post(f"{BASE}/grading/scales/", _scale(), format="json")
    assert created.status_code == 201, created.json()
    assert created.json()["is_default"] is True  # the first scale

    gap = _scale(
        name="Gappy",
        bands=[{"grade": "A", "low": 50, "high": 100}, {"grade": "B", "low": 0, "high": 40}],
    )
    response = admin.post(f"{BASE}/grading/scales/", gap, format="json").json()
    assert response["code"] == "invalid_scale"
    assert response["problems"] == ["No grade covers 41 – 49."]
    weights = admin.post(
        f"{BASE}/grading/scales/", _scale(name="W", exam_weight=60), format="json"
    ).json()
    assert "add up to 100%" in weights["detail"]
    assert admin.delete(f"{BASE}/grading/scales/{created.json()['id']}/").json()["code"] == (
        "default_scale"
    )


# --- grade levels, classes, departments --------------------------------------------------------


def test_levels_classes_and_order(admin):
    admin.post(f"{BASE}/levels/template/", {"template": "senior_high"}, format="json")
    levels = admin.get(f"{BASE}/levels/").json()
    assert [lvl["name"] for lvl in levels["levels"]] == ["SHS 1", "SHS 2", "SHS 3"]
    assert levels["summary"]["sentence"] == "3 grade levels · 12 classes · room for 540 students"

    added = admin.post(
        f"{BASE}/levels/",
        {"name": "SHS 4", "stage": "Senior High", "group": "shs", "sections": ["A"]},
        format="json",
    )
    assert added.status_code == 201 and added.json()["classes"][0]["name"] == "SHS 4A"
    ids = [lvl["id"] for lvl in admin.get(f"{BASE}/levels/").json()["levels"]]
    reordered = admin.post(
        f"{BASE}/levels/reorder/", {"ids": list(reversed(ids))}, format="json"
    ).json()
    assert reordered[0]["name"] == "SHS 4"
    assert (
        admin.post(f"{BASE}/levels/reorder/", {"ids": ids[:2]}, format="json").json()["code"]
        == "invalid_order"
    )

    shs1 = GradeLevel.objects.get(name="SHS 1")
    response = admin.post(
        f"{BASE}/classes/", {"level": str(shs1.public_id), "section": "a"}, format="json"
    )
    assert response.json()["code"] == "class_exists"
    science = admin.post(
        f"{BASE}/classes/",
        {"level": str(shs1.public_id), "section": "Science", "room": "Lab 2", "capacity": 40},
        format="json",
    ).json()
    assert science["name"] == "SHS 1 Science" and science["capacity"] == 40
    assert admin.get(f"{BASE}/classes/", {"q": "SHS 1A"}).json()["results"][0]["name"] == ("SHS 1A")
    assert admin.get(f"{BASE}/classes/", {"group": "jhs"}).json()["results"] == []

    assert admin.delete(f"{BASE}/levels/{shs1.public_id}/").status_code == 204
    assert not SchoolClass.objects.filter(level=shs1).exists()


def test_class_teachers_must_be_staff(admin, member):
    admin.post(f"{BASE}/levels/template/", {"template": "primary_only"}, format="json")
    teacher = member("teacher", name="Comfort Addo")
    parent = member("parent", name="Grace Boateng")
    options = admin.get(f"{BASE}/staff-options/").json()
    assert "Comfort Addo" in [o["full_name"] for o in options]
    assert "Grace Boateng" not in [o["full_name"] for o in options]
    school_class = SchoolClass.objects.first()
    url = f"{BASE}/classes/{school_class.public_id}/"
    ok = admin.patch(
        url, {"class_teacher": str(teacher.public_id), "room": "Room 11"}, format="json"
    ).json()
    assert ok["class_teacher"]["full_name"] == "Comfort Addo" and ok["room"] == "Room 11"
    bad = admin.patch(url, {"class_teacher": str(parent.public_id)}, format="json").json()
    assert bad["code"] == "invalid_teacher"


def test_departments(admin, member):
    head = member("teacher", name="Kojo Mensah")
    created = admin.post(
        f"{BASE}/departments/", {"name": "Mathematics", "head": str(head.public_id)}, format="json"
    )
    assert created.status_code == 201, created.json()
    assert created.json()["head"]["full_name"] == "Kojo Mensah"
    assert (
        admin.post(f"{BASE}/departments/", {"name": "mathematics"}, format="json").json()["code"]
        == "department_exists"
    )
    listing = admin.get(f"{BASE}/departments/").json()
    assert "Languages" in listing["suggestions"]
    assert admin.delete(f"{BASE}/departments/{created.json()['id']}/").status_code == 204


def test_teachers_can_look_but_not_change(member, sign_in):
    teacher = sign_in(member("teacher"))
    assert teacher.get(f"{BASE}/levels/").status_code == 200  # classes: view
    assert teacher.post(f"{BASE}/levels/", {"name": "X"}, format="json").status_code == 403
    assert teacher.get(f"{BASE}/years/").status_code == 403  # no academic setup
    assert teacher.get(f"{BASE}/calendar/").status_code == 200

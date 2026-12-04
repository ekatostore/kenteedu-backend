import struct
import zlib

import pytest
from django.core import mail

from apps.academics.models import AcademicYear, Department, GradingScale, SchoolClass
from apps.access.models import SchoolAccount
from apps.school.models import SchoolProfile, SetupProgress
from apps.tenancy.models import School

from .conftest import ALIAS, SchoolClient

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])

PROFILE = {
    "name": "Northbridge Academy",
    "short_name": "nba",
    "school_type": "basic-jhs",
    "ownership": "private",
    "motto": "Knowledge · Character",
    "year_founded": 1998,
    "email": "Info@Northbridge.edu.gh",
    "phone": "030 222 4580",
    "region": "Greater Accra",
    "city": "East Legon, Accra",
    "digital_address": "ga-492-7781",
    "street_address": "14 Lagos Avenue, East Legon",
}

YEAR = {
    "year": {
        "name": "2026/2027",
        "starts_on": "2026-09-08",
        "ends_on": "2027-07-23",
        "terms": [
            {
                "starts_on": "2026-09-08",
                "ends_on": "2026-12-18",
                "break_starts_on": "2026-10-26",
                "break_ends_on": "2026-10-30",
            },
            {"starts_on": "2027-01-12", "ends_on": "2027-04-02"},
            {"starts_on": "2027-04-27", "ends_on": "2027-07-23"},
        ],
    },
    "grading": {"preset": "ges_basic", "class_score_weight": 30, "exam_weight": 70},
}


@pytest.fixture
def admin(member, sign_in):
    account = member("school_admin", email="a.owusu@northbridge.edu.gh", name="Ama Owusu")
    return sign_in(account)


def test_admins_are_sent_to_setup_until_launch(admin, member, sign_in):
    me = admin.get("/api/v1/me/").json()
    assert me["setup"] == {"launched": False, "required": True}
    assert me["calendar"] is None
    teacher = sign_in(member("teacher"))
    assert teacher.get("/api/v1/me/").json()["setup"]["required"] is False
    assert teacher.get("/api/v1/setup/").status_code == 403


def test_the_whole_wizard(admin, sms_outbox):
    state = admin.get("/api/v1/setup/").json()
    assert state["current_step"] == "profile" and len(state["steps"]) == 6

    # Step 1: profile (written to the platform's copy too)
    response = admin.put("/api/v1/setup/profile/", PROFILE, format="json")
    assert response.status_code == 200, response.json()
    body = response.json()
    assert body["short_name"] == "NBA" and body["digital_address"] == "GA-492-7781"
    assert body["phone_display"] == "030 222 4580"
    platform = School.objects.get(slug="northbridge")
    assert platform.official_email == "info@northbridge.edu.gh"
    assert platform.city == "East Legon, Accra"

    # Step 2: year, terms, grading
    response = admin.put("/api/v1/setup/academic-year/", YEAR, format="json")
    assert response.status_code == 200, response.json()
    body = response.json()
    assert body["year"]["status"] == "current"
    assert [t["name"] for t in body["year"]["terms"]] == ["Term 1", "Term 2", "Term 3"]
    assert body["grading"]["name"] == "GES Basic (1 – 6)"
    assert body["grading"]["bands"][0] == {
        "grade": "1",
        "low": 80,
        "high": 100,
        "interpretation": "Highest",
        "remark": "Excellent",
    }

    # Step 3: modules
    response = admin.put(
        "/api/v1/setup/modules/",
        {"enabled": ["library", "fees", "discipline", "health", "documents", "messaging"]},
        format="json",
    )
    assert response.json()["enabled_count"] == 6
    library = next(m for m in response.json()["optional"] if m["id"] == "library")
    assert library["roles"] == ["Librarian"]

    # Step 4: classes from a template, plus departments
    response = admin.post(
        "/api/v1/academics/levels/template/", {"template": "ghana_basic"}, format="json"
    )
    assert response.json()["summary"]["grade_levels"] == 11
    assert response.json()["summary"]["classes"] == 28
    response = admin.put(
        "/api/v1/setup/classes/",
        {"departments": ["Languages", "Mathematics", "Science", "Science ", "ICT"]},
        format="json",
    )
    assert [d["name"] for d in response.json()["departments"]] == [
        "Languages",
        "Mathematics",
        "Science",
        "ICT",
    ]
    # Grade levels in Primary and JHS now use the GES scale.
    primary = next(lvl for lvl in response.json()["levels"] if lvl["name"] == "Primary 1")
    assert primary["grading_scale"]["name"] == "GES Basic (1 – 6)"
    assert response.json()["suggested_template"] == "ghana_basic"

    # Step 5: the team, invited at launch
    roles = {r["key"] for r in admin.get("/api/v1/setup/team/").json()["roles"]}
    assert {"teacher", "accountant", "librarian", "school_nurse", "school_admin"} <= roles
    assert "driver" not in roles  # transport is off
    assert "parent" not in roles and "super_admin" not in roles
    response = admin.put(
        "/api/v1/setup/team/",
        {
            "rows": [
                {
                    "full_name": "Kojo Mensah",
                    "identifier": "k.mensah@northbridge.edu.gh",
                    "role": "teacher",
                },
                {"full_name": "Abena Darko", "identifier": "024 551 2093", "role": "accountant"},
                {"full_name": "", "identifier": "", "role": ""},
            ]
        },
        format="json",
    )
    assert response.status_code == 200, response.json()
    assert [r["display"] for r in response.json()["rows"]] == [
        "k.mensah@northbridge.edu.gh",
        "024 551 2093",
    ]
    assert mail.outbox == []  # nobody is invited yet

    # Step 6: review and launch
    review = admin.get("/api/v1/setup/review/").json()
    assert review["profile"]["name"] == "Northbridge Academy"
    assert review["academic_year"]["terms"] == 3
    assert review["modules"]["core"] == 18 and "Library" in review["modules"]["on"]
    assert review["classes"]["classes"] == 28
    assert review["team"] == {"invitations": 2, "roles": ["Accountant", "Teacher"]}
    assert review["subscription"]["plan"] == "Term plan"
    assert review["problems"] == []

    assert admin.post("/api/v1/setup/launch/", {}, format="json").json()["code"] == (
        "confirmation_required"
    )
    launched = admin.post("/api/v1/setup/launch/", {"confirm": True}, format="json").json()
    assert [i["ok"] for i in launched["invitations"]] == [True, True]
    assert launched["redirect_to"] == "/dashboard"
    assert mail.outbox[-1].to == ["k.mensah@northbridge.edu.gh"]
    assert "invited you to sign in as Accountant" in sms_outbox[-1].message
    assert SchoolAccount.objects.filter(status="invited").count() == 2

    me = admin.get("/api/v1/me/").json()
    assert me["setup"]["launched"] is True and me["setup"]["required"] is False
    assert me["calendar"]["year"]["short_name"] == "2026/27"
    assert (
        admin.post("/api/v1/setup/launch/", {"confirm": True}, format="json").json()["code"]
        == "already_launched"
    )
    # Templates are for setting up only.
    assert (
        admin.post(
            "/api/v1/academics/levels/template/", {"template": "blank"}, format="json"
        ).status_code
        == 409
    )


def test_launch_needs_the_basics(admin):
    response = admin.post("/api/v1/setup/launch/", {"confirm": True}, format="json").json()
    assert response["code"] == "setup_incomplete"
    # (The profile already has the name, email and phone the platform was given.)
    assert {p["step"] for p in response["problems"]} == {"academic_year", "classes"}


def test_save_as_draft_keeps_the_step_open(admin):
    response = admin.put(
        "/api/v1/setup/profile/", {"motto": "Knowledge", "draft": True}, format="json"
    )
    assert response.status_code == 200
    assert admin.get("/api/v1/setup/").json()["current_step"] == "profile"
    response = admin.put("/api/v1/setup/profile/", {"email": ""}, format="json")
    assert response.status_code == 400 and "email" in response.json()
    response = admin.put("/api/v1/setup/profile/", {"motto": "Knowledge"}, format="json")
    assert response.status_code == 200
    assert admin.get("/api/v1/setup/").json()["current_step"] == "academic_year"


def test_team_rows_are_checked(admin):
    response = admin.put(
        "/api/v1/setup/team/",
        {
            "rows": [
                {"full_name": "Kojo Mensah", "identifier": "not an address", "role": "teacher"},
                {"full_name": "Yaw", "identifier": "024 551 2093", "role": "driver"},
            ]
        },
        format="json",
    )
    body = response.json()
    assert response.status_code == 400
    assert body["rows"]["0"] == {"identifier": ["Enter an email address or a Ghana phone number."]}
    assert body["rows"]["1"] == {"role": ["Choose a role."]}  # transport is off


def test_bad_dates_are_explained(admin):
    bad = {
        **YEAR,
        "year": {
            **YEAR["year"],
            "terms": [
                {"starts_on": "2026-09-08", "ends_on": "2026-12-18"},
                {"starts_on": "2026-12-01", "ends_on": "2027-04-02"},
            ],
        },
    }
    response = admin.put("/api/v1/setup/academic-year/", bad, format="json").json()
    assert response["code"] == "invalid_dates"
    assert response["problems"] == ["Term 2 must start after Term 1 ends."]
    assert AcademicYear.objects.count() == 0


# --- Settings → General, Modules, logo -----------------------------------------------------------


def test_general_settings(admin):
    response = admin.patch(
        "/api/v1/settings/general/",
        {
            "name": "Northbridge International Academy",
            "primary_colour": "#0a3d2a",
            "sms_sender_name": "NBRIDGE",
            "date_format": "dd_mm_yyyy",
        },
        format="json",
    )
    assert response.status_code == 200, response.json()
    assert response.json()["primary_colour"] == "#0A3D2A"
    assert School.objects.get(slug="northbridge").name == "Northbridge International Academy"
    assert SchoolProfile.objects.get().sms_sender_name == "NBRIDGE"
    bad = admin.patch(
        "/api/v1/settings/general/",
        {"primary_colour": "green", "sms_sender_name": "A very long name"},
        format="json",
    ).json()
    assert set(bad) >= {"primary_colour", "sms_sender_name"}


def test_modules_follow_permissions_straight_away(admin, member, sign_in):
    driver = sign_in(member("driver"))
    assert "transport" not in driver.get("/api/v1/me/").json()["permissions"]
    response = admin.put(
        "/api/v1/settings/modules/", {"enabled": ["transport", "fees"]}, format="json"
    )
    assert response.json()["enabled_count"] == 2
    assert "transport" in driver.get("/api/v1/me/").json()["permissions"]
    assert (
        admin.put("/api/v1/settings/modules/", {"enabled": ["spaceships"]}, format="json").json()[
            "code"
        ]
        == "invalid_module"
    )


def _png(side: int) -> bytes:
    header = struct.pack(">IIBBBBB", side, side, 8, 6, 0, 0, 0)
    chunk = b"IHDR" + header
    return (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", len(header))
        + chunk
        + struct.pack(">I", zlib.crc32(chunk))
    )


def test_logo(admin):
    from django.core.files.uploadedfile import SimpleUploadedFile

    small = SimpleUploadedFile("logo.png", _png(256), content_type="image/png")
    response = admin.post("/api/v1/settings/logo/", {"logo": small}, format="multipart")
    assert response.status_code == 400 and "512" in response.json()["detail"]

    good = SimpleUploadedFile("logo.png", _png(512), content_type="image/png")
    response = admin.post("/api/v1/settings/logo/", {"logo": good}, format="multipart")
    assert response.status_code == 201, response.json()

    visitor = SchoolClient()  # the sign-in page can show it
    image = visitor.get("/api/v1/school/logo/")
    assert image.status_code == 200 and image["Content-Type"] == "image/png"
    assert "sandbox" in image["Content-Security-Policy"]
    assert visitor.get("/api/v1/school/logo/", HTTP_IF_NONE_MATCH=image["ETag"]).status_code == 304
    assert (
        visitor.get("/api/v1/auth/school/").json()["logo_url"].startswith("/api/v1/school/logo/?v=")
    )

    evil = SimpleUploadedFile(
        "logo.svg", b"<svg><script>alert(1)</script></svg>", content_type="image/svg+xml"
    )
    assert (
        admin.post("/api/v1/settings/logo/", {"logo": evil}, format="multipart").json()["code"]
        == "invalid_logo"
    )


def test_setup_records_land_in_the_school_database(admin):
    admin.put("/api/v1/setup/academic-year/", YEAR, format="json")
    assert GradingScale.objects.using(ALIAS).count() == 1
    assert SetupProgress.objects.using(ALIAS).get().completed_steps == ["academic_year"]
    assert not SchoolClass.objects.exists() and not Department.objects.exists()

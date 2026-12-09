import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.access.models import SchoolAccount
from apps.communication import rules
from apps.communication.models import ChatWallpaperPhoto, Participant

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])

PREFS = "/api/v1/messages/preferences/"
PHOTO = "/api/v1/messages/preferences/wallpaper/photo/"
SETTINGS = "/api/v1/messages/settings/"


def _id(account) -> str:
    return str(SchoolAccount.objects.get(pk=account.pk).public_id)


def _photo(width=4000, height=3000) -> SimpleUploadedFile:
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (width, height), (30, 120, 90)).save(out, format="JPEG", quality=95)
    return SimpleUploadedFile("beach.jpg", out.getvalue(), "image/jpeg")


@pytest.fixture
def chat_with(messaging_on, people, sign_in):
    mother = sign_in(people["mother"])
    made = mother.post(
        "/api/v1/messages/",
        {"kind": "direct", "to": _id(people["teacher"]), "text": "Good morning"},
        format="json",
    ).json()
    return mother, made["id"]


def test_which_wallpaper_a_chat_shows():
    assert rules.wallpaper_for("", "", "kente") == "kente"
    assert rules.wallpaper_for("", "sky", "kente") == "sky"
    assert rules.wallpaper_for("photo", "sky", "kente") == "photo"
    assert rules.wallpaper_for("retired", "", "also-retired") == rules.DEFAULT_WALLPAPER


def test_the_school_default_and_my_own(chat_with, admin):
    mother, _ = chat_with
    start = mother.get(PREFS).json()
    assert start["wallpaper"] == "" and start["school_wallpaper"] == "doodles"
    assert start["wallpaper_photo"] is None and start["wallpaper_dim"] == 0

    assert admin.put(SETTINGS, {"default_wallpaper": "kente"}, format="json").status_code == 200
    assert admin.put(SETTINGS, {"default_wallpaper": "photo"}, format="json").status_code == 400
    assert mother.get(PREFS).json()["school_wallpaper"] == "kente"
    assert mother.put(SETTINGS, {"default_wallpaper": "sky"}, format="json").status_code == 403

    saved = mother.put(PREFS, {"wallpaper": "night", "wallpaper_dim": 30}, format="json")
    assert saved.status_code == 200
    assert saved.json()["wallpaper"] == "night" and saved.json()["wallpaper_dim"] == 30
    assert mother.put(PREFS, {"wallpaper_dim": 90}, format="json").status_code == 400
    assert mother.put(PREFS, {"wallpaper": "disco"}, format="json").status_code == 400
    assert mother.put(PREFS, {"wallpaper": ""}, format="json").json()["wallpaper"] == ""


def test_one_conversation_its_own_for_me_only(chat_with, people, sign_in):
    mother, conversation = chat_with
    changed = mother.patch(
        f"/api/v1/messages/{conversation}/settings/", {"wallpaper": "mint"}, format="json"
    )
    assert changed.status_code == 200 and changed.json()["wallpaper"] == "mint"
    listed = mother.get("/api/v1/messages/").json()["results"]
    assert next(c for c in listed if c["id"] == conversation)["wallpaper"] == "mint"
    teacher = sign_in(people["teacher"])
    assert (
        teacher.get(f"/api/v1/messages/{conversation}/").json()["conversation"]["wallpaper"] == ""
    )
    bad = mother.patch(
        f"/api/v1/messages/{conversation}/settings/", {"wallpaper": "photo"}, format="json"
    )
    assert bad.status_code == 400 and bad.json()["code"] == "no_wallpaper_photo"


def test_my_photo(chat_with, people, sign_in):
    mother, conversation = chat_with
    uploaded = mother.post(PHOTO, {"file": _photo()}, format="multipart")
    assert uploaded.status_code == 201, uploaded.json()
    photo = uploaded.json()["wallpaper_photo"]
    assert (photo["width"], photo["height"]) == (1920, 1440)
    assert photo["url"].startswith(PHOTO + "?v=")

    got = mother.get(photo["url"])
    assert got.status_code == 200 and got["Content-Type"] == "image/jpeg"
    assert got.content.startswith(b"\xff\xd8\xff")
    assert "private" in got["Cache-Control"]
    stored = ChatWallpaperPhoto.objects.get(account=people["mother"])
    assert stored.size < 400_000

    mother.patch(
        f"/api/v1/messages/{conversation}/settings/", {"wallpaper": "photo"}, format="json"
    )
    mother.put(PREFS, {"wallpaper": "photo"}, format="json")

    teacher = sign_in(people["teacher"])
    assert teacher.get(PHOTO).status_code == 404

    junk = SimpleUploadedFile("x.jpg", b"%PDF-1.7 nope", "image/jpeg")
    assert mother.post(PHOTO, {"file": junk}, format="multipart").status_code == 400

    removed = mother.delete(PHOTO).json()
    assert removed["wallpaper_photo"] is None and removed["wallpaper"] == ""
    assert (
        Participant.objects.get(
            account=people["mother"], conversation__public_id=conversation
        ).wallpaper
        == ""
    )
    assert mother.get(PHOTO).status_code == 404

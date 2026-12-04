"""Student and staff photos: the profile picture and the ID card's photo.

Kept in the documents storage (apps.documents.storage: the private R2 bucket, or a folder
locally) under schools/<school>/photos/, whether or not the Documents module is on. Each
upload is checked from its first bytes (JPEG or PNG, up to 5 MB), turned upright, cropped
to a square and saved as a 480 px JPEG, so a 6 MB phone photo becomes about 40 KB.
"""

import contextlib
import io
import uuid

from django.utils import timezone

from apps.audit.services import record_event
from apps.core.errors import ApiError, Conflict
from apps.documents import storage

MAX_BYTES = 5 * 1024 * 1024
SIZE = 480
MAGIC = (b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n")


def _square_jpeg(data: bytes) -> bytes:
    from PIL import Image, ImageOps

    from apps.core.files import open_image

    image = ImageOps.exif_transpose(open_image(data, what="photo"))
    image = ImageOps.fit(image.convert("RGB"), (SIZE, SIZE), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    image.save(out, "JPEG", quality=85, optimize=True)
    return out.getvalue()


def _check(upload) -> bytes:
    if upload.size > MAX_BYTES:
        raise ApiError(
            "Photos can be up to 5 MB.", code="file_too_big", extra={"file": ["Up to 5 MB."]}
        )
    data = upload.read()
    if not data.startswith(MAGIC):
        raise ApiError(
            "Upload a JPEG or PNG photo.", code="invalid_file", extra={"file": ["JPEG or PNG."]}
        )
    return data


def save(person, upload, *, school, by=None, request=None):
    """person: a Student or Staff. Replaces any photo they had."""
    if not storage.configured():
        raise Conflict("Photo uploads aren’t set up for this school yet.", code="storage_off")
    content = _square_jpeg(_check(upload))
    key = f"schools/{school.pk}/photos/{uuid.uuid4().hex}.jpg"
    store = storage.get_storage()
    try:
        store.put(key, content, "image/jpeg")
    except storage.StorageError as error:
        raise ApiError(
            "The photo couldn’t be saved just now. Try again in a minute.",
            code="storage_failed",
            status=503,
        ) from error
    old = person.photo_key
    person.photo_key, person.photo_at = key, timezone.now()
    person.save(update_fields=["photo_key", "photo_at", "updated_at"])
    if old:
        _drop(old)
    record_event(
        "people.photo_changed", actor=by, target=person, summary=person.full_name, request=request
    )
    return person


def remove(person, *, by=None, request=None):
    if not person.photo_key:
        return person
    old = person.photo_key
    person.photo_key, person.photo_at = "", None
    person.save(update_fields=["photo_key", "photo_at", "updated_at"])
    _drop(old)
    record_event(
        "people.photo_removed", actor=by, target=person, summary=person.full_name, request=request
    )
    return person


def _drop(key: str) -> None:
    with contextlib.suppress(storage.StorageError):  # an orphaned photo costs a few KB
        storage.get_storage().delete(key)


def read(person) -> tuple[str | None, bytes | None]:
    """(a signed link, None) from the bucket, or (None, the JPEG) from a folder."""
    store = storage.get_storage()
    try:
        link = store.link(
            person.photo_key, filename=f"{person.public_id}.jpg", content_type="image/jpeg"
        )
        return (link, None) if link else (None, store.read(person.photo_key))
    except storage.StorageError:
        return None, None


def content(person) -> bytes | None:
    """The JPEG itself (for the ID card PDF), or None."""
    if not person.photo_key or not storage.configured():
        return None
    try:
        return storage.get_storage().read(person.photo_key)
    except storage.StorageError:
        return None


def url(kind: str, person) -> str:
    """Where the app loads the photo from ("" without one); the time busts the cache."""
    if not person.photo_key:
        return ""
    stamp = int(person.photo_at.timestamp()) if person.photo_at else 0
    return f"/api/v1/{kind}/{person.public_id}/photo/?v={stamp}"

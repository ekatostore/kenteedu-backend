"""Pictures for image blocks: JPEG or PNG up to 5 MB, turned upright and made at most
1200 px wide (twice the email's width, sharp on phones), kept in the documents storage
under schools/<id>/newsletters/ or platform/newsletters/."""

import io
import uuid

from apps.core.errors import ApiError, Conflict
from apps.documents import storage

from .models import NewsletterImage

MAX_BYTES = 5 * 1024 * 1024
MAX_WIDTH = 1200
JPEG, PNG = b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n"


def _shrink(data: bytes) -> tuple[bytes, str, int, int]:
    from PIL import Image, ImageOps

    from apps.core.files import open_image

    image = ImageOps.exif_transpose(open_image(data, what="picture"))
    if image.width > MAX_WIDTH:
        height = round(image.height * MAX_WIDTH / image.width)
        image = image.resize((MAX_WIDTH, height), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    if data.startswith(PNG):
        image.save(out, "PNG", optimize=True)
        kind = "image/png"
    else:
        image.convert("RGB").save(out, "JPEG", quality=85, optimize=True, progressive=True)
        kind = "image/jpeg"
    return out.getvalue(), kind, image.width, image.height


def save(upload, *, school_pk: int | None, by=None) -> NewsletterImage:
    if not storage.configured():
        raise Conflict("Picture uploads aren’t set up yet (DOCUMENTS_STORAGE).", code="storage_off")
    if upload.size > MAX_BYTES:
        raise ApiError(
            "Pictures can be up to 5 MB.", code="file_too_big", extra={"file": ["Up to 5 MB."]}
        )
    data = upload.read()
    if not data.startswith((JPEG, PNG)):
        raise ApiError(
            "Upload a JPEG or PNG picture.", code="invalid_file", extra={"file": ["JPEG or PNG."]}
        )
    content, kind, width, height = _shrink(data)
    folder = f"schools/{school_pk}" if school_pk else "platform"
    ending = "png" if kind == "image/png" else "jpg"
    key = f"{folder}/newsletters/{uuid.uuid4().hex}.{ending}"
    try:
        storage.get_storage().put(key, content, kind)
    except storage.StorageError as error:
        raise ApiError(
            "The picture couldn’t be saved just now. Try again in a minute.",
            code="storage_failed",
            status=503,
        ) from error
    return NewsletterImage.objects.create(
        key=key,
        content_type=kind,
        width=width,
        height=height,
        size=len(content),
        uploaded_by=by,
    )


def read(image: NewsletterImage) -> bytes | None:
    try:
        return storage.get_storage().read(image.key)
    except (storage.StorageError, OSError):
        return None

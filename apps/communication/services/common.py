"""What the communication services share: scopes and attachments."""

import re

from apps.academics.models import SchoolClass
from apps.core.errors import ApiError

from ..models import Attachment

MAX_ATTACHMENT = 10 * 1024 * 1024
ATTACHMENT_TYPES = {
    "application/pdf": b"%PDF-",
    "image/png": b"\x89PNG\r\n\x1a\n",
    "image/jpeg": b"\xff\xd8\xff",
}
THUMBNAIL_SIZE = 480  # px, the longer side


def voice_type(data: bytes) -> str | None:
    """What browsers record with MediaRecorder: WebM/Opus (Chrome, Firefox, Android), Ogg/Opus,
    or MP4/AAC (Safari, iPhone). Checked from the first bytes."""
    if data.startswith(b"\x1a\x45\xdf\xa3"):
        return "audio/webm"
    if data.startswith(b"OggS"):
        return "audio/ogg"
    if len(data) > 12 and data[4:8] == b"ftyp":
        return "audio/mp4"
    return None


def whole_school(account) -> bool:
    return account.role.data_scope == "all" or account.role.is_system


def own_classes(account):
    """Classes a teacher leads or teaches (Phase 6 data scope)."""
    from apps.people.services import scope

    return SchoolClass.objects.filter(pk__in=scope.class_ids_for(account))


def own_attachment(attachment, account) -> None:
    """A file can only be attached by the person who uploaded it. Ids are random, but a
    file's id seen elsewhere (a forwarded link) must not let someone re-send that file."""
    if attachment is not None and attachment.uploaded_by_id != account.user_id:
        raise ApiError(
            "Upload the file again to attach it.",
            code="invalid_file",
            extra={"attachment": ["Upload the file again to attach it."]},
        )


def store_attachment(upload, *, by=None, voice: bool = False, duration=None) -> Attachment:
    """A PDF or image up to 10 MB, or (voice=True, chat only) a voice note up to two minutes
    and 2 MB. The type is checked from the file's first bytes, not the name the browser gives
    it. Pictures get a small JPEG copy for the chat."""
    from .. import rules

    limit = rules.VOICE_MAX_BYTES if voice else MAX_ATTACHMENT
    if upload.size > limit:
        message = "Voice notes can be up to 2 minutes." if voice else "Files can be up to 10 MB."
        raise ApiError(message, code="file_too_big", extra={"file": [message]})
    data = upload.read()
    if voice:
        kind = voice_type(data)
        if kind is None:
            raise ApiError(
                "That recording couldn’t be read.",
                code="invalid_file",
                extra={"file": ["That recording couldn’t be read."]},
            )
        seconds = _seconds(duration)
        extension = {"audio/webm": "webm", "audio/ogg": "ogg", "audio/mp4": "m4a"}[kind]
        return Attachment.objects.create(
            filename=f"Voice note.{extension}",
            content_type=kind,
            size=len(data),
            content=data,
            duration=seconds,
            uploaded_by=by,
        )
    kind = next((t for t, magic in ATTACHMENT_TYPES.items() if data.startswith(magic)), None)
    if kind is None:
        raise ApiError(
            "Attach a PDF, PNG or JPEG.",
            code="invalid_file",
            extra={"file": ["Attach a PDF, PNG or JPEG."]},
        )
    name = re.sub(r"[^\w .()-]", "_", upload.name or "attachment").strip() or "attachment"
    name = name[-200:]
    extra = _picture(data) if kind.startswith("image/") else {}
    return Attachment.objects.create(
        filename=name, content_type=kind, size=len(data), content=data, uploaded_by=by, **extra
    )


def _seconds(duration) -> int:
    from .. import rules

    try:
        seconds = round(float(duration))
    except (TypeError, ValueError):
        seconds = 0
    if seconds < 1 or seconds > rules.VOICE_MAX_SECONDS:
        raise ApiError(
            "Voice notes can be up to 2 minutes.",
            code="invalid",
            extra={"duration": ["Voice notes can be up to 2 minutes."]},
        )
    return seconds


def _picture(data: bytes) -> dict:
    """Width, height and a JPEG thumbnail (checked and decoded with the 40 MP limit)."""
    import io

    from PIL import Image, ImageOps

    from apps.core.files import open_image

    image = open_image(data, what="picture")
    image = ImageOps.exif_transpose(image)
    width, height = image.size
    small = image.convert("RGB")
    small.thumbnail((THUMBNAIL_SIZE, THUMBNAIL_SIZE), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    small.save(out, format="JPEG", quality=78, optimize=True)
    return {"width": width, "height": height, "thumbnail": out.getvalue()}

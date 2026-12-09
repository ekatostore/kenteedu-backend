import io

from django.db import transaction

from apps.core.errors import ApiError

from .. import rules
from ..models import ChatPreference, ChatWallpaperPhoto, Participant

MAGIC = (b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n")


def has_photo(account) -> bool:
    return ChatWallpaperPhoto.objects.filter(account=account).exists()


def photo_info(account) -> dict | None:
    found = (
        ChatWallpaperPhoto.objects.filter(account=account)
        .values("updated_at", "width", "height")
        .first()
    )
    if found is None:
        return None
    version = int(found["updated_at"].timestamp())
    return {
        "url": f"/api/v1/messages/preferences/wallpaper/photo/?v={version}",
        "width": found["width"],
        "height": found["height"],
    }


def check_choice(account, key: str) -> str:
    if key in ("", *rules.WALLPAPERS):
        return key
    if key == rules.PHOTO_WALLPAPER:
        if not has_photo(account):
            raise ApiError(
                "Choose a photo first.",
                code="no_wallpaper_photo",
                extra={"wallpaper": ["Choose a photo first."]},
            )
        return key
    raise ApiError(
        "That wallpaper isn’t available.",
        code="invalid",
        extra={"wallpaper": ["That wallpaper isn’t available."]},
    )


def _scaled_jpeg(data: bytes) -> tuple[bytes, int, int]:
    from PIL import Image, ImageOps

    from apps.core.files import open_image

    image = ImageOps.exif_transpose(open_image(data, what="photo")).convert("RGB")
    image.thumbnail((rules.WALLPAPER_EDGE, rules.WALLPAPER_EDGE), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    image.save(out, "JPEG", quality=82, optimize=True, progressive=True)
    return out.getvalue(), image.width, image.height


def save_photo(account, upload) -> ChatWallpaperPhoto:
    if upload.size > rules.WALLPAPER_MAX_BYTES:
        raise ApiError(
            "Photos can be up to 10 MB.", code="file_too_big", extra={"file": ["Up to 10 MB."]}
        )
    data = upload.read()
    if not data.startswith(MAGIC):
        raise ApiError(
            "Choose a JPEG or PNG photo.", code="invalid_file", extra={"file": ["JPEG or PNG."]}
        )
    content, width, height = _scaled_jpeg(data)
    found, _ = ChatWallpaperPhoto.objects.update_or_create(
        account=account,
        defaults={"content": content, "width": width, "height": height, "size": len(content)},
    )
    return found


def remove_photo(account) -> None:
    with transaction.atomic():
        ChatWallpaperPhoto.objects.filter(account=account).delete()
        ChatPreference.objects.filter(account=account, wallpaper=rules.PHOTO_WALLPAPER).update(
            wallpaper=""
        )
        Participant.objects.filter(account=account, wallpaper=rules.PHOTO_WALLPAPER).update(
            wallpaper=""
        )


def photo_bytes(account) -> bytes | None:
    found = ChatWallpaperPhoto.objects.filter(account=account).values_list("content", flat=True)
    content = found.first()
    return bytes(content) if content is not None else None

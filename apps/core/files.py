import io

from django.http import HttpResponse
from django.utils.http import content_disposition_header

from apps.core.errors import ApiError

MAX_IMAGE_PIXELS = 40_000_000
IMAGE_FORMATS = {"JPEG", "PNG"}


def unreadable(message: str) -> ApiError:
    return ApiError(message, code="invalid_file", extra={"file": [message]})


def open_image(data: bytes, *, what: str = "picture"):
    from PIL import Image, UnidentifiedImageError

    try:
        image = Image.open(io.BytesIO(data))
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, ValueError) as error:
        raise unreadable(f"That {what} couldn’t be read.") from error
    if image.format not in IMAGE_FORMATS:
        raise unreadable("Upload a JPEG or PNG.")
    width, height = image.size
    if width < 1 or height < 1 or width * height > MAX_IMAGE_PIXELS:
        raise unreadable(f"That {what} is too large. Use one under 40 megapixels.")
    try:
        image.load()
    except (OSError, Image.DecompressionBombError, ValueError, SyntaxError) as error:
        raise unreadable(f"That {what} couldn’t be read.") from error
    return image


def set_download(response: HttpResponse, filename: str, *, inline: bool = False) -> HttpResponse:
    header = content_disposition_header(as_attachment=not inline, filename=filename or "file")
    if header:
        response["Content-Disposition"] = header
    response["X-Content-Type-Options"] = "nosniff"
    response.setdefault("Cache-Control", "private, no-store")
    return response

"""Shared, careful handling of files people upload and download (security review, 3 Dec 2026).

- open_image: opens a JPEG or PNG without letting a small file that claims to be enormous
  (a "decompression bomb") use up the server's memory.
- attachment_headers: the download headers for a file whose name a person chose.
"""

import io

from django.http import HttpResponse
from django.utils.http import content_disposition_header

from apps.core.errors import ApiError

# 40 megapixels is far above any phone photo; decoding one takes about 160 MB at most.
MAX_IMAGE_PIXELS = 40_000_000
IMAGE_FORMATS = {"JPEG", "PNG"}


def unreadable(message: str) -> ApiError:
    return ApiError(message, code="invalid_file", extra={"file": [message]})


def open_image(data: bytes, *, what: str = "picture"):
    """A Pillow image for JPEG or PNG bytes, checked before any pixels are decoded."""
    from PIL import Image, UnidentifiedImageError

    try:
        image = Image.open(io.BytesIO(data))  # reads the header only
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, ValueError) as error:
        raise unreadable(f"That {what} couldn’t be read.") from error
    if image.format not in IMAGE_FORMATS:
        raise unreadable("Upload a JPEG or PNG.")
    width, height = image.size
    if width < 1 or height < 1 or width * height > MAX_IMAGE_PIXELS:
        raise unreadable(f"That {what} is too large. Use one under 40 megapixels.")
    try:
        image.load()  # decode now, so a damaged file fails here
    except (OSError, Image.DecompressionBombError, ValueError, SyntaxError) as error:
        raise unreadable(f"That {what} couldn’t be read.") from error
    return image


def set_download(response: HttpResponse, filename: str, *, inline: bool = False) -> HttpResponse:
    """Content-Disposition for a name someone chose (quotes, accents and other scripts are
    encoded the standard way), never a guessed type, never kept by a shared computer. The
    types themselves are checked from the file's first bytes when it's uploaded."""
    header = content_disposition_header(as_attachment=not inline, filename=filename or "file")
    if header:
        response["Content-Disposition"] = header
    response["X-Content-Type-Options"] = "nosniff"
    response.setdefault("Cache-Control", "private, no-store")
    return response

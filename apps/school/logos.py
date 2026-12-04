"""Checks for an uploaded school logo (screen 03: "Square PNG or SVG, at least 512 × 512").
Pure Python: no image library needed for these two formats."""

import re
import struct
from dataclasses import dataclass

MAX_BYTES = 1024 * 1024  # 1 MB
MIN_SIDE = 512
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

# SVGs are kept only if they can't run anything: no scripts, event handlers, external
# references, embedded HTML, entity tricks or animations that rewrite a link. The check also
# runs on the text with character references (&#106;avascript:) decoded, so encoding a
# forbidden word doesn't get it through. They're also served with a sandboxing CSP, and
# browsers never run scripts in an SVG shown with <img>.
_SVG_DANGEROUS = re.compile(
    rb"<\s*script|<\s*foreignObject|<\s*iframe|<\s*embed|<\s*object|<\s*handler|"
    rb"\son[a-z]+\s*=|javascript\s*:|vbscript\s*:|data\s*:\s*text/html|"
    rb"<!DOCTYPE[^>]*\[|<!ENTITY|<\?xml-stylesheet|@import|"
    rb"xlink:href\s*=\s*[\"'](?!#)|\shref\s*=\s*[\"'](?!#)|"
    rb"<\s*(?:animate|set)\b[^>]*attributeName\s*=\s*[\"'](?:xlink:)?href|"
    rb"url\s*\(\s*[\"']?\s*(?!#)[a-z]+\s*:",
    re.IGNORECASE,
)


def _svg_is_dangerous(data: bytes) -> bool:
    if _SVG_DANGEROUS.search(data):
        return True
    import html

    decoded = html.unescape(data.decode("utf-8", errors="ignore"))
    # Whitespace and control characters inside "java\tscript:" are ignored by browsers.
    squeezed = re.sub(r"[\x00-\x20]+(?=[a-z]*\s*:)", "", decoded, flags=re.IGNORECASE)
    return any(
        _SVG_DANGEROUS.search(text.encode("utf-8", errors="ignore")) for text in (decoded, squeezed)
    )


@dataclass(frozen=True)
class Logo:
    content_type: str
    width: int | None  # None for SVG (vector)
    height: int | None


class LogoError(ValueError):
    pass


def inspect(data: bytes) -> Logo:
    if not data:
        raise LogoError("Choose a file to upload.")
    if len(data) > MAX_BYTES:
        raise LogoError("Use a logo under 1 MB.")
    if data.startswith(PNG_SIGNATURE):
        return _png(data)
    head = data[:1024].lstrip().lower()
    if head.startswith(b"<?xml") or head.startswith(b"<svg") or b"<svg" in head:
        return _svg(data)
    raise LogoError("Upload a PNG or SVG file.")


def _png(data: bytes) -> Logo:
    # The IHDR chunk always comes first: length (4) + "IHDR" (4) + width (4) + height (4).
    if len(data) < 24 or data[12:16] != b"IHDR":
        raise LogoError("That PNG file looks damaged.")
    width, height = struct.unpack(">II", data[16:24])
    if width != height:
        raise LogoError(f"Use a square logo (this one is {width} × {height} px).")
    if width < MIN_SIDE:
        raise LogoError(f"Use a logo at least {MIN_SIDE} × {MIN_SIDE} px (this one is {width}).")
    return Logo("image/png", width, height)


def _svg(data: bytes) -> Logo:
    if _svg_is_dangerous(data):
        raise LogoError(
            "This SVG contains scripts or links. Export it again as a plain SVG or PNG."
        )
    if b"<svg" not in data.lower():
        raise LogoError("Upload a PNG or SVG file.")
    return Logo("image/svg+xml", None, None)

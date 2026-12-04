"""A newsletter's content: a list of blocks, checked here and drawn as an email.

    {"id": "b1", "type": "heading", "text": "End of term"}
    {"id": "b2", "type": "text", "text": "Paragraphs, **bold**, [links](https://…) and - lists"}
    {"id": "b3", "type": "image", "image": "<image id>", "alt": "", "caption": "", "link": ""}
    {"id": "b4", "type": "button", "label": "See the calendar", "url": "https://…"}
    {"id": "b5", "type": "divider"}

Everything typed is escaped: the only formatting is what the text rules above make, so a
newsletter can't carry scripts or break the email's layout. Images are uploaded first
(images.py) and referred to by id. Pure Python apart from looking the images up.
"""

import re
from dataclasses import dataclass, field

from django.utils.html import escape

from apps.core.errors import ApiError

MAX_BLOCKS = 60
TYPES = ("heading", "text", "image", "button", "divider")
LIMITS = {
    "heading": 150,
    "text": 5000,
    "alt": 150,
    "caption": 200,
    "label": 40,
    "url": 1000,
    "link": 1000,
}
CONTENT_WIDTH = 544  # the email is 600 px wide with 28 px padding

LINK = re.compile(r"\[([^\]\n]{1,200})\]\(((?:https?://|mailto:)[^\s)]{1,1000})\)")
BOLD = re.compile(r"\*\*(\S(?:.*?\S)?)\*\*")
BARE_URL = re.compile(r"\bhttps?://[^\s<>\"']+")
HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")
BULLET = re.compile(r"^\s*[-*•]\s+")


def good_url(url: str) -> bool:
    return bool(re.match(r"^(https?://[^\s/]+\S*|mailto:[^\s@]+@[^\s@]+)$", url or ""))


# --- checking ------------------------------------------------------------------------------------


def clean(raw, *, images: set[str] | None = None, sending: bool = False) -> list[dict]:
    """The blocks as they're kept. `images`: the image ids that exist (None: don't check).
    `sending`: empty text and buttons without an address are refused instead of kept."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ApiError("Give the content as a list of blocks.", code="invalid")
    if len(raw) > MAX_BLOCKS:
        raise ApiError(f"A newsletter can have up to {MAX_BLOCKS} blocks.", code="invalid")
    blocks: list[dict] = []
    problems: list[dict] = []
    for index, item in enumerate(raw):
        block, wrong = _one(item, index, images=images, sending=sending)
        blocks.append(block)
        problems.append(wrong)
    if any(problems):
        first = next(p for p in problems if p)
        message = next(iter(first.values()))[0]
        raise ApiError(message, code="invalid", extra={"blocks": problems})
    return blocks


def _text(item: dict, key: str) -> str:
    value = item.get(key, "")
    return value.strip() if isinstance(value, str) else ""


def _one(item, index: int, *, images, sending) -> tuple[dict, dict]:
    if not isinstance(item, dict) or item.get("type") not in TYPES:
        return {}, {"type": ["Choose a kind of block."]}
    kind = item["type"]
    block_id = str(item.get("id") or f"b{index + 1}")[:20]
    block: dict = {"id": block_id, "type": kind}
    wrong: dict[str, list[str]] = {}

    def text(key: str, *, required: bool, name: str) -> str:
        value = _text(item, key)
        limit = LIMITS["heading" if key == "text" and kind == "heading" else key]
        if len(value) > limit:
            wrong[key] = [f"{name} can be up to {limit} characters."]
        elif required and sending and not value:
            wrong[key] = [f"Add the {name.lower()}, or remove this block."]
        return value

    if kind == "heading":
        block["text"] = text("text", required=True, name="Heading")
    elif kind == "text":
        block["text"] = text("text", required=True, name="Text")
    elif kind == "button":
        block["label"] = text("label", required=True, name="Button text")
        url = text("url", required=True, name="Link")
        if url and not good_url(url):
            wrong["url"] = ["Use a full web address (https://…) or mailto:."]
        block["url"] = url
    elif kind == "image":
        image = _text(item, "image")
        if image and images is not None and image not in images:
            wrong["image"] = ["That picture isn’t there any more. Upload it again."]
        elif sending and not image:
            wrong["image"] = ["Upload a picture, or remove this block."]
        block["image"] = image
        block["alt"] = text("alt", required=False, name="Description")
        block["caption"] = text("caption", required=False, name="Caption")
        link = text("link", required=False, name="Link")
        if link and not good_url(link):
            wrong["link"] = ["Use a full web address (https://…)."]
        block["link"] = link
    return block, wrong


def image_ids(blocks: list[dict]) -> list[str]:
    return [b["image"] for b in blocks if b.get("type") == "image" and b.get("image")]


def has_content(blocks: list[dict]) -> bool:
    return any(b.get("type") != "divider" for b in blocks)


# --- inline text ---------------------------------------------------------------------------------


def _link_html(url: str, label_html: str, colour: str) -> str:
    return (
        f'<a href="{escape(url)}" style="color:{colour};text-decoration:underline;">'
        f"{label_html}</a>"
    )


def _plain_html(value: str, colour: str, *, links: bool = True) -> str:
    html = escape(value)
    html = BOLD.sub(r"<strong>\1</strong>", html)
    if links:

        def autolink(match: re.Match) -> str:
            url = match.group(0)
            trail = ""
            while url and url[-1] in ".,;:!?)":
                trail, url = url[-1] + trail, url[:-1]
            return _link_html(url.replace("&amp;", "&"), url, colour) + trail

        html = BARE_URL.sub(autolink, html)
    return html


def inline_html(value: str, colour: str) -> str:
    out, position = [], 0
    for match in LINK.finditer(value):
        out.append(_plain_html(value[position : match.start()], colour))
        out.append(
            _link_html(match.group(2), _plain_html(match.group(1), colour, links=False), colour)
        )
        position = match.end()
    out.append(_plain_html(value[position:], colour))
    return "".join(out)


def inline_text(value: str) -> str:
    value = LINK.sub(lambda m: f"{m.group(1)} ({m.group(2)})", value)
    return BOLD.sub(r"\1", value)


def _paragraphs(value: str) -> list[list[str]]:
    chunks = re.split(r"\n\s*\n", value.replace("\r\n", "\n").strip())
    return [[line.rstrip() for line in chunk.split("\n")] for chunk in chunks if chunk.strip()]


# --- drawing -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Look:
    colour: str = "#123B2A"  # headings band and buttons
    accent: str = "#E3A72F"  # the thin stripe at the top
    images: dict = field(default_factory=dict)  # image id → (url, width, height)


def colour(value: str, fallback: str) -> str:
    return value if value and HEX.match(value) else fallback


P = 'style="margin:0 0 14px;font-size:16px;line-height:1.6;color:#1E1D19;"'


def block_html(block: dict, look: Look) -> str:
    kind = block.get("type")
    if kind == "heading":
        return (
            '<h2 style="margin:24px 0 10px;font-family:Arial,Helvetica,sans-serif;'
            f'font-size:22px;line-height:1.3;color:{look.colour};">'
            f"{escape(block.get('text', ''))}</h2>"
        )
    if kind == "text":
        parts = []
        for lines in _paragraphs(block.get("text", "")):
            if all(BULLET.match(line) for line in lines):
                items = "".join(
                    '<li style="margin:0 0 6px;">'
                    f"{inline_html(BULLET.sub('', line), look.colour)}</li>"
                    for line in lines
                )
                parts.append(
                    '<ul style="margin:0 0 14px;padding-left:22px;font-size:16px;'
                    f'line-height:1.6;color:#1E1D19;">{items}</ul>'
                )
            else:
                body = "<br>".join(inline_html(line, look.colour) for line in lines)
                parts.append(f"<p {P}>{body}</p>")
        return "".join(parts)
    if kind == "image":
        found = look.images.get(block.get("image", ""))
        if found is None:
            return ""
        url, width, _height = found
        shown = min(width, CONTENT_WIDTH)
        image = (
            f'<img src="{escape(url)}" width="{shown}" alt="{escape(block.get("alt", ""))}" '
            f'style="display:block;width:100%;max-width:{shown}px;height:auto;border:0;'
            'border-radius:10px;margin:0 auto;">'
        )
        if block.get("link"):
            image = f'<a href="{escape(block["link"])}" style="text-decoration:none;">{image}</a>'
        caption = block.get("caption", "")
        caption_html = (
            '<div style="margin:6px 0 0;font-size:13px;line-height:1.4;color:#5C5747;'
            f'text-align:center;">{escape(caption)}</div>'
            if caption
            else ""
        )
        return f'<div style="margin:8px 0 18px;">{image}{caption_html}</div>'
    if kind == "button":
        return (
            '<table role="presentation" cellpadding="0" cellspacing="0" style="margin:8px 0 20px;">'
            f'<tr><td style="border-radius:10px;background:{look.colour};">'
            f'<a href="{escape(block.get("url", ""))}" '
            'style="display:inline-block;padding:12px 22px;'
            "font-family:Arial,Helvetica,sans-serif;font-size:15px;font-weight:700;color:#FFFFFF;"
            f'text-decoration:none;border-radius:10px;">{escape(block.get("label", ""))}</a>'
            "</td></tr></table>"
        )
    if kind == "divider":
        return '<hr style="border:0;border-top:1px solid #ECE2C8;margin:24px 0;">'
    return ""


def block_text(block: dict) -> str:
    kind = block.get("type")
    if kind == "heading":
        return block.get("text", "").upper()
    if kind == "text":
        return "\n\n".join(
            "\n".join(inline_text(line) for line in lines)
            for lines in _paragraphs(block.get("text", ""))
        )
    if kind == "image":
        words = block.get("caption") or block.get("alt")
        text = f"[Picture: {words}]" if words else ""
        return f"{text} {block['link']}".strip() if block.get("link") else text
    if kind == "button":
        return f"{block.get('label', '')}: {block.get('url', '')}"
    if kind == "divider":
        return "———"
    return ""


def body_html(blocks: list[dict], look: Look) -> str:
    return "\n".join(html for html in (block_html(b, look) for b in blocks) if html)


def body_text(blocks: list[dict]) -> str:
    return "\n\n".join(text for text in (block_text(b) for b in blocks) if text)

"""The block content: checking, the small text rules and drawing (no database)."""

import pytest

from apps.core.errors import ApiError
from apps.newsletters import blocks as b


def test_blocks_are_checked_and_tidied():
    clean = b.clean(
        [
            {"id": "x1", "type": "heading", "text": "  End of term  "},
            {"type": "text", "text": "Hello"},
            {"type": "button", "label": "Calendar", "url": "https://northbridge.example.test/"},
            {"type": "divider", "junk": "dropped"},
        ]
    )
    assert clean[0] == {"id": "x1", "type": "heading", "text": "End of term"}
    assert clean[1]["id"] == "b2"
    assert clean[3] == {"id": "b4", "type": "divider"}

    with pytest.raises(ApiError) as bad:
        b.clean([{"type": "text", "text": "ok"}, {"type": "video"}])
    assert bad.value.extra["blocks"] == [{}, {"type": ["Choose a kind of block."]}]

    with pytest.raises(ApiError) as link:
        b.clean([{"type": "button", "label": "Go", "url": "javascript:alert(1)"}])
    assert "url" in link.value.extra["blocks"][0]

    # A draft may have empty blocks; sending doesn't.
    assert b.clean([{"type": "text", "text": ""}])[0]["text"] == ""
    with pytest.raises(ApiError):
        b.clean([{"type": "text", "text": ""}], sending=True)
    with pytest.raises(ApiError) as gone:
        b.clean([{"type": "image", "image": "abc"}], images={"other"})
    assert "image" in gone.value.extra["blocks"][0]


def test_text_rules_escape_everything_else():
    html = b.inline_html(
        "<b>hi</b> **bold** [site](https://a.test/x?y=1&z=2) www https://b.test.", "#123456"
    )
    assert "&lt;b&gt;hi&lt;/b&gt;" in html
    assert "<strong>bold</strong>" in html
    assert 'href="https://a.test/x?y=1&amp;z=2"' in html
    assert 'href="https://b.test"' in html and "</a>." in html  # the full stop isn't the link's
    assert b.inline_text("**Hi** [site](https://a.test)") == "Hi site (https://a.test)"

    drawn = b.block_html({"type": "text", "text": "- one\n- two\n\nPara\nline"}, b.Look())
    assert drawn.count("<li") == 2 and "Para<br>line" in drawn
    assert (
        b.body_text(
            [
                {"type": "heading", "text": "News"},
                {"type": "button", "label": "Go", "url": "https://x.test"},
            ]
        )
        == "NEWS\n\nGo: https://x.test"
    )


def test_images_are_drawn_from_the_look():
    look = b.Look(images={"i1": ("https://api.example.test/i1", 1200, 800)})
    drawn = b.block_html({"type": "image", "image": "i1", "alt": "Sports day", "link": ""}, look)
    assert 'width="544"' in drawn and 'alt="Sports day"' in drawn
    assert b.block_html({"type": "image", "image": "missing"}, look) == ""

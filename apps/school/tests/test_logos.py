"""Security review (3 Dec 2026): an uploaded SVG logo is kept only if it can't run or load
anything, however the forbidden parts are spelt. Pure Python."""

import pytest

from apps.school import logos

PLAIN = (
    b'<?xml version="1.0" encoding="UTF-8"?>'
    b'<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" '
    b'"http://www.w3.org/Graphics/SVG/1.1/DTD/svg11.dtd">'
    b'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
    b'viewBox="0 0 10 10"><defs><linearGradient id="g"/></defs>'
    b'<rect fill="url(#g)" width="10" height="10"/><use xlink:href="#g"/>'
    b"<text>A &amp; B &#169;</text></svg>"
)


def test_a_plain_svg_is_kept():
    assert logos.inspect(PLAIN).content_type == "image/svg+xml"


@pytest.mark.parametrize(
    "svg",
    [
        b"<svg><script>alert(1)</script></svg>",
        b'<svg onload="alert(1)"></svg>',
        b'<svg><a xlink:href="&#106;avascript:alert(1)"><text>x</text></a></svg>',
        b'<svg><a href="java&#9;script:alert(1)"><text>x</text></a></svg>',
        b'<svg><a><animate attributeName="href" values="x"/><text>x</text></a></svg>',
        b'<!DOCTYPE svg [<!ENTITY a "b">]><svg/>',
        b'<svg><style>@import "https://example.com/x.css";</style></svg>',
        b'<svg><rect fill="url(https://example.com/x)"/></svg>',
        b'<svg><image href="https://example.com/x.png"/></svg>',
        b"<svg><foreignObject><body/></foreignObject></svg>",
        b'<?xml version="1.0"?><?xml-stylesheet href="x.css"?><svg/>',
    ],
)
def test_svgs_that_could_run_or_load_something_are_refused(svg):
    with pytest.raises(logos.LogoError):
        logos.inspect(svg)

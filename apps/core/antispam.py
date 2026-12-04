"""Quiet bot filtering for public forms. Pure Python.

The website's forms carry a hidden "honeypot" field that people never see or fill in, and
record how long the form was open. A bot gives itself away by filling the honeypot or
sending faster than a person can type. Bots get a normal-looking success response — so they
learn nothing — but nothing is saved or sent.

The browser sends both values in a "meta" object. Clients that leave meta out (another
server, a script) are treated as people and limited by the rate limits instead.
"""

from collections.abc import Mapping
from typing import Any

MIN_FILL_TIME_MS = 3_000  # matches the frontend


def looks_like_bot(meta: Mapping[str, Any] | None) -> bool:
    if not isinstance(meta, Mapping):
        return False
    honeypot = meta.get("honeypot")
    if isinstance(honeypot, str) and honeypot.strip():
        return True
    elapsed = meta.get("elapsed_ms")
    return (
        isinstance(elapsed, int | float)
        and not isinstance(elapsed, bool)
        and (0 <= elapsed < MIN_FILL_TIME_MS)
    )

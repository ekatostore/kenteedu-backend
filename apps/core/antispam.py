from collections.abc import Mapping
from typing import Any

MIN_FILL_TIME_MS = 3_000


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

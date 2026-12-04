"""The password rules on screens 09 and 11. Pure Python.

"At least 10 characters · A number · A symbol · Not used before". The first three are
checked here (the website shows them live); "not used before" and Django's common-password
and similarity checks need the database, so apps.access.services.passwords adds them.
"""

import re

MIN_LENGTH = 10
HISTORY_SIZE = 5  # "not used before" looks at this many previous passwords

RULES = {
    "length": f"At least {MIN_LENGTH} characters",
    "number": "A number",
    "symbol": "A symbol",
    "not_reused": "Not used before",
}

_NUMBER = re.compile(r"\d")
_SYMBOL = re.compile(r"[^A-Za-z0-9\s]")


def check(password: str, *, min_length: int = MIN_LENGTH) -> dict[str, bool]:
    """Which of the rules (except not_reused) the password meets."""
    return {
        "length": len(password) >= min_length,
        "number": bool(_NUMBER.search(password)),
        "symbol": bool(_SYMBOL.search(password)),
    }


def strength(password: str) -> int:
    """0–4 for the strength bar: rules met, plus one for 14+ characters with mixed case."""
    score = sum(check(password).values())
    if len(password) >= 14 and password.lower() != password and password.upper() != password:
        score += 1
    return min(score, 4)


def problems(password: str) -> list[str]:
    """The rules a password breaks, as sentences for the form."""
    met = check(password)
    messages = {
        "length": f"Use at least {MIN_LENGTH} characters.",
        "number": "Add a number.",
        "symbol": "Add a symbol, like ! or #.",
    }
    return [messages[rule] for rule, ok in met.items() if not ok]

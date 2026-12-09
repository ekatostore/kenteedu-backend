import re

MIN_LENGTH = 10
HISTORY_SIZE = 5

RULES = {
    "length": f"At least {MIN_LENGTH} characters",
    "number": "A number",
    "symbol": "A symbol",
    "not_reused": "Not used before",
}

_NUMBER = re.compile(r"\d")
_SYMBOL = re.compile(r"[^A-Za-z0-9\s]")


def check(password: str, *, min_length: int = MIN_LENGTH) -> dict[str, bool]:
    return {
        "length": len(password) >= min_length,
        "number": bool(_NUMBER.search(password)),
        "symbol": bool(_SYMBOL.search(password)),
    }


def strength(password: str) -> int:
    score = sum(check(password).values())
    if len(password) >= 14 and password.lower() != password and password.upper() != password:
        score += 1
    return min(score, 4)


def problems(password: str) -> list[str]:
    met = check(password)
    messages = {
        "length": f"Use at least {MIN_LENGTH} characters.",
        "number": "Add a number.",
        "symbol": "Add a symbol, like ! or #.",
    }
    return [messages[rule] for rule, ok in met.items() if not ok]

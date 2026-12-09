import re

SLUG_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,38}[a-z0-9]$")

RESERVED_SLUGS: frozenset[str] = frozenset(
    {"www", "admin", "api", "app", "console", "mail", "news", "status", "support", "help"}
)


def is_school_slug(value: str) -> bool:
    return bool(SLUG_PATTERN.match(value)) and value not in RESERVED_SLUGS


def school_slug_from_host(host: str, root_domain: str) -> str | None:
    hostname = host.strip().lower().rstrip(".")
    if hostname.startswith("["):
        return None
    hostname = hostname.split(":", 1)[0]
    root = root_domain.strip().lower().split(":", 1)[0].rstrip(".")
    if not root or not hostname.endswith(f".{root}"):
        return None
    label = hostname[: -len(root) - 1]
    if "." in label or not is_school_slug(label):
        return None
    return label

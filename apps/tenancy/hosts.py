"""Work out which school a request is for from its address. Pure Python.

Each school lives at <slug>.<TENANT_ROOT_DOMAIN>, e.g. northbridge.kenteedu.com. Mirrors the
frontend's src/lib/tenant.ts — keep the pattern and reserved list in step.
"""

import re

# Lowercase letters, digits and hyphens; 2–40 characters; no leading or trailing hyphen.
SLUG_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,38}[a-z0-9]$")

# Subdomains that can never belong to a school.
RESERVED_SLUGS: frozenset[str] = frozenset(
    {"www", "admin", "api", "app", "console", "mail", "news", "status", "support", "help"}
)


def is_school_slug(value: str) -> bool:
    return bool(SLUG_PATTERN.match(value)) and value not in RESERVED_SLUGS


def school_slug_from_host(host: str, root_domain: str) -> str | None:
    """'northbridge.kenteedu.com:443' with root 'kenteedu.com' → 'northbridge'.

    Returns None for the root domain itself, reserved names (www, api, ...), deeper
    subdomains (a.b.kenteedu.com) and other domains.
    """
    hostname = host.strip().lower().rstrip(".")
    if hostname.startswith("["):  # IPv6 literal, never a school
        return None
    hostname = hostname.split(":", 1)[0]
    root = root_domain.strip().lower().split(":", 1)[0].rstrip(".")
    if not root or not hostname.endswith(f".{root}"):
        return None
    label = hostname[: -len(root) - 1]
    if "." in label or not is_school_slug(label):
        return None
    return label

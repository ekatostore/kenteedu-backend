"""Show IP addresses without revealing them in full ('41.66.x.x'). Pure Python."""

import ipaddress


def mask_ip(value: str | None) -> str:
    if not value:
        return ""
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return ""
    if address.version == 4:
        first, second, *_ = str(address).split(".")
        return f"{first}.{second}.x.x"
    groups = address.exploded.split(":")
    return f"{groups[0].lstrip('0') or '0'}:{groups[1].lstrip('0') or '0'}:x:x:x:x:x:x"

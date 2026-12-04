"""Which permission a view asks for an HTTP method (school and console views alike)."""

from rest_framework import exceptions


def required_for(view, method: str):
    """What a view asks for this HTTP method. A view that lists its methods
    (`{"GET": …, "PATCH": …}`) answers 405 for any method it doesn't list, so a handler it
    inherits (a subclass of a detail view, say) is never open by accident. `"*"` covers the
    rest; `None` (no dict) means anyone signed in."""
    required = getattr(view, "permission_required", None)
    if not isinstance(required, dict):
        return required
    if method == "OPTIONS":
        return None
    key = "GET" if method == "HEAD" else method
    if key in required:
        return required[key]
    if "*" in required:
        return required["*"]
    raise exceptions.MethodNotAllowed(method)

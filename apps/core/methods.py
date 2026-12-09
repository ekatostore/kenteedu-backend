from rest_framework import exceptions


def required_for(view, method: str):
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

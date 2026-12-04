"""One error format for every API response, matching the frontend's src/lib/api/errors.ts.

Every error body has:
    "code":   stable, machine-readable ("validation_error", "throttled", "not_found", ...)
    "detail": a sentence that is safe to show to the person
Validation errors also carry the field messages, nested like the request body:
    {"code": "validation_error", "detail": "Please check the highlighted fields.",
     "contact": {"email": ["Enter your email address."]}}
A top-level field that is itself called "code" or "detail" (a subject's code, say) can't sit
beside them, so its messages go under "field_errors" instead:
    {"code": "code_taken", "detail": "...", "field_errors": {"code": ["Already used."]}}
"""

import logging

from django.core.exceptions import PermissionDenied
from django.http import Http404
from rest_framework import exceptions, status
from rest_framework.views import exception_handler

logger = logging.getLogger(__name__)

ENVELOPE_KEYS = frozenset({"code", "detail"})

VALIDATION_MESSAGE = "Please check the highlighted fields."
THROTTLED_MESSAGE = "You’ve sent this a few times already. Please wait a little and try again."
SERVER_ERROR_MESSAGE = "Something went wrong on our side. Please try again in a moment."

# DRF's default codes → the ones the frontend sees.
_CODE_NAMES = {
    "invalid": "validation_error",
    "parse_error": "invalid_request",
    "not_authenticated": "not_authenticated",
    "authentication_failed": "authentication_failed",
    "permission_denied": "permission_denied",
    "not_found": "not_found",
    "method_not_allowed": "method_not_allowed",
    "unsupported_media_type": "unsupported_media_type",
    "throttled": "throttled",
}


def _code_for(exc: exceptions.APIException) -> str:
    code = str(getattr(exc.detail, "code", None) or exc.default_code)
    return _CODE_NAMES.get(code, code)


def _merge(body: dict, fields: dict) -> dict:
    """Add field messages (or extra values) without overwriting the envelope's own keys."""
    for key, value in fields.items():
        if key in ENVELOPE_KEYS:
            body.setdefault("field_errors", {})[key] = value
        else:
            body[key] = value
    return body


def api_exception_handler(exc, context):
    if isinstance(exc, Http404):
        exc = exceptions.NotFound()
    elif isinstance(exc, PermissionDenied):
        exc = exceptions.PermissionDenied()

    response = exception_handler(exc, context)
    if response is None:
        # Not an API exception: let Django log it and return the JSON 500 (core.views).
        return None

    if isinstance(exc, exceptions.ValidationError):
        detail = exc.detail
        body: dict = {"code": "validation_error", "detail": VALIDATION_MESSAGE}
        if isinstance(detail, dict):
            _merge(body, detail)
            non_field = detail.get("non_field_errors")
            if non_field:
                body["detail"] = str(non_field[0])
        elif isinstance(detail, list) and detail:
            body["detail"] = str(detail[0])
            body["non_field_errors"] = [str(item) for item in detail]
        response.data = body
        return response

    if isinstance(exc, exceptions.Throttled):
        response.data = {"code": "throttled", "detail": THROTTLED_MESSAGE}
        if exc.wait is not None:
            response.data["retry_after_seconds"] = int(exc.wait)
        return response

    message = exc.detail if isinstance(exc.detail, str) else SERVER_ERROR_MESSAGE
    if response.status_code >= status.HTTP_500_INTERNAL_SERVER_ERROR:
        logger.error("API error %s: %s", response.status_code, exc)
        message = SERVER_ERROR_MESSAGE
    response.data = {"code": _code_for(exc), "detail": str(message)}
    # Extra machine-readable fields from apps.core.errors.ApiError (e.g. current_stage).
    _merge(response.data, getattr(exc, "extra", None) or {})
    return response

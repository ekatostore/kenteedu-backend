"""Errors with a stable code (and optional extra fields) that views and services raise.

    raise ApiError("Someone else moved this request.", code="stage_changed", status=409,
                   extra={"current_stage": "contacted"})
→ 409 {"code": "stage_changed", "detail": "...", "current_stage": "contacted"}
"""

from typing import Any

from rest_framework import status as http
from rest_framework.exceptions import APIException


class ApiError(APIException):
    status_code = http.HTTP_400_BAD_REQUEST
    default_code = "bad_request"
    default_detail = "We couldn’t complete that request."

    def __init__(
        self,
        detail: str | None = None,
        *,
        code: str | None = None,
        status: int | None = None,
        extra: dict[str, Any] | None = None,
    ):
        if status is not None:
            self.status_code = status
        super().__init__(detail or self.default_detail, code or self.default_code)
        self.extra = extra or {}


class Conflict(ApiError):
    status_code = http.HTTP_409_CONFLICT
    default_code = "conflict"


class NotFoundError(ApiError):
    status_code = http.HTTP_404_NOT_FOUND
    default_code = "not_found"
    default_detail = "We couldn’t find that."

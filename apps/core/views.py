"""Health checks and JSON error pages."""

import logging

from django.db import connection
from django.http import HttpRequest, JsonResponse
from django.views.decorators.cache import never_cache
from django.views.defaults import page_not_found
from django.views.defaults import server_error as html_server_error

from .exceptions import SERVER_ERROR_MESSAGE

logger = logging.getLogger(__name__)


@never_cache
def health(request: HttpRequest) -> JsonResponse:
    """Liveness: the process is up. Render's health check calls this."""
    return JsonResponse({"status": "ok"})


@never_cache
def readiness(request: HttpRequest) -> JsonResponse:
    """Readiness: the platform database answers. Use for monitoring, not Render's check."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except Exception:
        logger.exception("Readiness check failed: database unavailable")
        return JsonResponse({"status": "unavailable", "database": "down"}, status=503)
    return JsonResponse({"status": "ok", "database": "up"})


def _is_api(request: HttpRequest) -> bool:
    return request.path.startswith("/api/")


def not_found(request: HttpRequest, exception: Exception | None = None):
    if _is_api(request):
        return JsonResponse(
            {"code": "not_found", "detail": "There’s nothing at this address."}, status=404
        )
    return page_not_found(request, exception)


def server_error(request: HttpRequest):
    if _is_api(request):
        return JsonResponse({"code": "server_error", "detail": SERVER_ERROR_MESSAGE}, status=500)
    return html_server_error(request)


def csrf_failure(request: HttpRequest, reason: str = ""):
    """Django's CSRF check failed (missing or wrong X-CSRFToken header, or an untrusted Origin)."""
    if _is_api(request):
        return JsonResponse(
            {
                "code": "csrf_failed",
                "detail": "Your session security check failed. Reload the page and try again.",
            },
            status=403,
        )
    from django.views.csrf import csrf_failure as default_csrf_failure

    return default_csrf_failure(request, reason=reason)

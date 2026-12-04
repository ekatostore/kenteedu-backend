"""Error monitoring with Sentry (the API and the Celery worker). Off until SENTRY_DSN is set.

Nothing personal is sent: no cookies, no request bodies, no IP addresses or user details, and
one-time tokens are cut out of addresses. Each error is tagged with the school (its
subdomain) and the service (web or worker), so the team can see who's affected.
"""

import logging
import re

logger = logging.getLogger(__name__)

SECRET_PARAMS = re.compile(r"((?:^|[?&])(?:token|ticket|code|password|secret)=)[^&#]*", re.I)
DROP_HEADERS = {"cookie", "authorization", "x-csrftoken", "x-paystack-signature", "svix-signature"}


def scrub_url(url: str) -> str:
    return SECRET_PARAMS.sub(r"\1[removed]", url or "")


def scrub(event: dict, hint=None) -> dict:
    request = event.get("request") or {}
    request.pop("cookies", None)
    request.pop("data", None)
    if "url" in request:
        request["url"] = scrub_url(request["url"])
    if isinstance(request.get("query_string"), str):
        request["query_string"] = scrub_url(request["query_string"])
    headers = request.get("headers")
    if isinstance(headers, dict):
        request["headers"] = {k: v for k, v in headers.items() if k.lower() not in DROP_HEADERS}
    event.pop("user", None)
    for crumb in (event.get("breadcrumbs") or {}).get("values", []) or []:
        data = crumb.get("data") or {}
        for key in ("url", "to", "from"):
            if isinstance(data.get(key), str):
                data[key] = scrub_url(data[key])
    return event


def init(*, dsn: str, environment: str, release: str, traces: float, service: str) -> bool:
    if not dsn:
        return False
    try:
        import sentry_sdk
        from sentry_sdk.integrations.celery import CeleryIntegration
        from sentry_sdk.integrations.django import DjangoIntegration
    except ImportError:
        logger.warning(
            "SENTRY_DSN is set but sentry-sdk isn't installed (pip install -r requirements.txt)."
        )
        return False
    sentry_sdk.init(
        dsn=dsn,
        environment=environment,
        release=release or None,
        server_name=service,
        integrations=[DjangoIntegration(), CeleryIntegration()],
        traces_sample_rate=traces,
        send_default_pii=False,
        max_request_body_size="never",
        before_send=scrub,
    )
    sentry_sdk.set_tag("service", service)
    return True


def tag_school(slug: str | None) -> None:
    """Called for every school request and school job: errors say which school."""
    try:
        import sentry_sdk
    except ImportError:
        return
    if sentry_sdk.is_initialized():
        sentry_sdk.set_tag("school", slug or "platform")

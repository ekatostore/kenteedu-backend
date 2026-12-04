"""Find the school a request is for, from its address, and use that school's database.

<slug>.<TENANT_ROOT_DOMAIN> → School → the whole request runs inside
use_school_database(school_<id>). The school app's frontend forwards /api calls here, so
the original address arrives in X-Forwarded-Host (USE_X_FORWARDED_HOST in production).

Unknown → 404 school_not_found · being set up → 503 school_setting_up ·
suspended → 403 school_suspended (with the message staff wrote) ·
schema update failed or running → 503 school_updating ·
read-only → changes refused with 403 school_read_only (reading and signing in still work).
"""

from dataclasses import dataclass
from types import SimpleNamespace

from django.conf import settings
from django.core.cache import cache
from django.http import HttpRequest, JsonResponse

from . import statuses
from .context import use_modules, use_school_database
from .hosts import school_slug_from_host

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
# Paths that keep working in read-only mode: signing in and out, renewing (09/09),
# answering KenteEdu support (a read-only school may need it most), and turning phone
# notifications on or off (they still tell people to renew).
READ_ONLY_ALLOWED_PREFIXES = (
    "/api/v1/auth/",
    "/api/v1/billing/",
    "/api/v1/settings/support-access/",
    "/api/v1/notifications/push/",
)


@dataclass(frozen=True)
class SchoolRoute:
    """What the middleware needs, small enough to cache."""

    pk: int
    slug: str
    name: str
    status: str
    database_status: str
    database_name: str
    server_url_env: str
    suspension_message: str
    allowed_modules: tuple[str, ...] = ()
    public_id: str = ""

    @property
    def enabled_modules(self) -> frozenset[str]:
        """Optional modules switched on for this school (fees, library, transport...)."""
        return frozenset(self.allowed_modules)

    @property
    def address(self) -> str:
        return f"{self.slug}.{settings.TENANT_ROOT_DOMAIN}"

    @property
    def alias(self) -> str:
        from .naming import connection_alias

        return connection_alias(self.pk)

    @property
    def database_server(self):
        return SimpleNamespace(url_env=self.server_url_env, __str__=lambda: self.server_url_env)


def resolve(slug: str) -> SchoolRoute | None:
    from .models import SCHOOL_CACHE_PREFIX, School

    key = f"{SCHOOL_CACHE_PREFIX}{slug}"
    cached = cache.get(key)
    if cached is not None:
        return SchoolRoute(**cached) if cached else None
    school = School.objects.select_related("database_server").filter(slug=slug).first()
    if school is None:
        cache.set(key, {}, settings.SCHOOL_LOOKUP_CACHE_SECONDS)
        return None
    route = SchoolRoute(
        pk=school.pk,
        slug=school.slug,
        name=school.name,
        status=school.status,
        database_status=school.database_status,
        database_name=school.database_name,
        server_url_env=school.database_server.url_env,
        suspension_message=school.suspension_message,
        allowed_modules=tuple(school.allowed_modules or ()),
        public_id=str(school.public_id),
    )
    cache.set(key, route.__dict__, settings.SCHOOL_LOOKUP_CACHE_SECONDS)
    return route


def _refuse(status: int, code: str, detail: str, **extra) -> JsonResponse:
    return JsonResponse({"code": code, "detail": detail, **extra}, status=status)


class TenantMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request: HttpRequest):
        try:
            host = request.get_host()
        except Exception:  # DisallowedHost: CommonMiddleware reports it
            host = ""
        slug = school_slug_from_host(host, settings.TENANT_ROOT_DOMAIN)
        request.school_slug = slug
        request.school = None
        if slug is None:
            return self.get_response(request)

        if request.path.startswith(f"/{settings.ADMIN_URL}"):
            # The platform admin site is never served on a school's address.
            return _refuse(404, "not_found", "Not found.")

        route = resolve(slug)
        if route is None or route.status in {statuses.DRAFT, statuses.ARCHIVED}:
            return _refuse(404, "school_not_found", "There’s no school at this address.")
        if route.status in {statuses.PROVISIONING, statuses.FAILED}:
            return _refuse(503, "school_setting_up", "This school is still being set up.")
        if route.status == statuses.SUSPENDED:
            return _refuse(
                403,
                "school_suspended",
                route.suspension_message or "This school’s account is suspended.",
            )
        if route.database_status != statuses.DB_HEALTHY:
            return _refuse(
                503,
                "school_updating",
                "We’re updating this school’s system. Please try again in a few minutes.",
            )
        if (
            route.status in statuses.READ_ONLY_STATES
            and request.method not in SAFE_METHODS
            and not request.path.startswith(READ_ONLY_ALLOWED_PREFIXES)
        ):
            return _refuse(
                403,
                "school_read_only",
                "This school is in read-only mode until its subscription is renewed.",
            )

        from config.monitoring import tag_school

        from . import databases

        tag_school(route.slug)
        request.school = route
        with use_school_database(databases.register(route)), use_modules(route.enabled_modules):
            return self.get_response(request)

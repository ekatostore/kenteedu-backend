"""URL routes. Everything public lives under /api/; the Django admin is for platform staff."""

from django.conf import settings
from django.contrib import admin
from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView

from apps.access import urls as access_urls
from apps.core.views import health, readiness
from apps.school import urls as school_urls
from apps.support import urls as support_urls

api_v1 = [
    path("onboarding/", include("apps.onboarding.urls")),
    path("contact/", include("apps.contact.urls")),
    path("console/", include("apps.console.urls")),
    path("schools/", include("apps.tenancy.urls")),
    # A school's own API: only answers on <slug>.<TENANT_ROOT_DOMAIN> (apps.access).
    path("auth/", include((access_urls.auth, "school-auth"))),
    path("auth/support/", include((support_urls.auth, "support-auth"))),
    path("me/", include((access_urls.me, "school-me"))),
    path("settings/support-access/", include((support_urls.settings_, "support-access"))),
    path("settings/", include((access_urls.settings_, "school-settings"))),
    path("settings/", include((school_urls.settings_, "school-general"))),
    path("setup/", include((school_urls.setup, "school-setup"))),
    path("school/", include((school_urls.school, "school-public"))),
    path("academics/", include(("apps.academics.urls", "academics"))),
    path("timetable/", include(("apps.timetable.urls", "timetable"))),
    path("live/", include(("apps.live.urls", "live"))),
    path("attendance/", include(("apps.attendance.urls", "attendance"))),
    path("exams/", include(("apps.exams.urls", "exams"))),
    path("lesson-notes/", include(("apps.lesson_notes.urls", "lesson_notes"))),
    path("discipline/", include(("apps.discipline.urls", "discipline"))),
    path("health/", include(("apps.health.urls", "health"))),
    path("library/", include(("apps.library.urls", "library"))),
    path("transport/", include(("apps.transport.urls", "transport"))),
    path("hostel/", include(("apps.hostel.urls", "hostel"))),
    path("inventory/", include(("apps.inventory.urls", "inventory"))),
    path("documents/", include(("apps.documents.urls", "documents"))),
    path("newsletters/", include(("apps.newsletters.urls", "newsletters"))),
    path("campuses/", include(("apps.campuses.urls", "campuses"))),
    path("fees/", include(("apps.fees.urls", "fees"))),
    path("dashboard/", include(("apps.dashboards.urls", "dashboard"))),
    path("reports/", include(("apps.reports.urls", "reports"))),
    path("billing/", include(("apps.billing.urls", "billing"))),
    # notifications/, announcements/, message-templates/, messages/, attachments/
    path("", include(("apps.communication.urls", "communication"))),
    # students/, guardians/, staff/, subjects/
    path("", include(("apps.people.urls", "people"))),
]

urlpatterns = [
    path("api/health/", health, name="health"),
    path("api/health/ready/", readiness, name="readiness"),
    path("api/v1/", include(api_v1)),
]

# The Django admin (password only): on locally, off in production unless asked for.
if settings.DJANGO_ADMIN_ENABLED:
    urlpatterns += [path(settings.ADMIN_URL, admin.site.urls)]

if settings.API_DOCS_ENABLED:
    urlpatterns += [
        path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
        path("api/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="docs"),
    ]

admin.site.site_header = f"{settings.PRODUCT_NAME} platform admin"
admin.site.site_title = f"{settings.PRODUCT_NAME} admin"
admin.site.index_title = "Platform data"

# JSON instead of HTML error pages for API callers.
handler404 = "apps.core.views.not_found"
handler500 = "apps.core.views.server_error"

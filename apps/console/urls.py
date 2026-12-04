"""/api/v1/console/… — the platform console API (docs/phase-2-console.md)."""

from django.urls import path

from apps.audit.console_views import AuditExportView, AuditLogView
from apps.backups.console_urls import urlpatterns as backup_urls
from apps.billing.console_urls import urlpatterns as billing_urls
from apps.newsletters.console_urls import urlpatterns as newsletter_urls
from apps.notifications import console_views as notifications
from apps.onboarding import console_views as onboarding
from apps.support.console_urls import urlpatterns as support_urls
from apps.tenancy.console_urls import urlpatterns as tenancy_urls

from . import views
from .overview import OverviewView

app_name = "console"

urlpatterns = [
    # Sign-in (screen 01)
    path("auth/csrf/", views.CsrfView.as_view(), name="csrf"),
    path("auth/sign-in/", views.SignInView.as_view(), name="sign-in"),
    path("auth/sign-out/", views.SignOutView.as_view(), name="sign-out"),
    path("auth/me/", views.MeView.as_view(), name="me"),
    path("auth/setup/inspect/", views.SetupInspectView.as_view(), name="setup-inspect"),
    path("auth/setup/complete/", views.SetupCompleteView.as_view(), name="setup-complete"),
    # Overview (02)
    path("overview/", OverviewView.as_view(), name="overview"),
    # Team & access (10)
    path("team/", views.TeamView.as_view(), name="team"),
    path("team/invitations/", views.InvitationsView.as_view(), name="invitations"),
    path(
        "team/invitations/<uuid:invitation_id>/", views.InvitationView.as_view(), name="invitation"
    ),
    path(
        "team/invitations/<uuid:invitation_id>/resend/",
        views.InvitationResendView.as_view(),
        name="invitation-resend",
    ),
    path("team/<uuid:member_id>/", views.TeamMemberView.as_view(), name="member"),
    *[
        path(
            f"team/<uuid:member_id>/{action}/",
            views.TeamMemberActionView.as_view(member_action=action),
            name=f"member-{action}",
        )
        for action in ("deactivate", "reactivate", "unlock", "reset-two-step")
    ],
    # Onboarding (11, 12, 16)
    path("onboarding/requests/", onboarding.RequestListView.as_view(), name="requests"),
    path(
        "onboarding/requests/summary/",
        onboarding.RequestSummaryView.as_view(),
        name="requests-summary",
    ),
    path(
        "onboarding/requests/mark-seen/",
        onboarding.RequestMarkSeenView.as_view(),
        name="requests-mark-seen",
    ),
    path(
        "onboarding/requests/export/",
        onboarding.RequestExportView.as_view(),
        name="requests-export",
    ),
    path(
        "onboarding/requests/<uuid:request_id>/",
        onboarding.RequestDetailView.as_view(),
        name="request",
    ),
    path(
        "onboarding/requests/<uuid:request_id>/assign/",
        onboarding.RequestAssignView.as_view(),
        name="request-assign",
    ),
    path(
        "onboarding/requests/<uuid:request_id>/transition/",
        onboarding.RequestTransitionView.as_view(),
        name="request-transition",
    ),
    path(
        "onboarding/requests/<uuid:request_id>/notes/",
        onboarding.RequestNotesView.as_view(),
        name="request-notes",
    ),
    path(
        "onboarding/requests/<uuid:request_id>/activity/",
        onboarding.RequestActivityView.as_view(),
        name="request-activity",
    ),
    path(
        "onboarding/requests/<uuid:request_id>/demos/",
        onboarding.RequestDemosView.as_view(),
        name="request-demos",
    ),
    path(
        "onboarding/requests/<uuid:request_id>/school-draft/",
        onboarding.RequestSchoolDraftView.as_view(),
        name="request-school-draft",
    ),
    path(
        "onboarding/demos/<uuid:demo_id>/cancel/",
        onboarding.DemoCancelView.as_view(),
        name="demo-cancel",
    ),
    path("onboarding/hosts/", onboarding.HostsView.as_view(), name="hosts"),
    # Notifications (13)
    path("notifications/", notifications.NotificationListView.as_view(), name="notifications"),
    path(
        "notifications/read-all/",
        notifications.NotificationReadAllView.as_view(),
        name="notifications-read-all",
    ),
    path(
        "notifications/preferences/",
        notifications.PreferencesView.as_view(),
        name="notification-preferences",
    ),
    path(
        "notifications/<uuid:notification_id>/read/",
        notifications.NotificationReadView.as_view(),
        name="notification-read",
    ),
    # Audit log (17)
    path("audit-log/", AuditLogView.as_view(), name="audit-log"),
    path("audit-log/export/", AuditExportView.as_view(), name="audit-log-export"),
    # Settings (18)
    path("settings/", views.PlatformSettingsView.as_view(), name="settings"),
    path("system/health/", views.SystemHealthView.as_view(), name="system-health"),
    # Schools and databases (03–06, 09, 15)
    *tenancy_urls,
    *backup_urls,
    # Billing (07, 08, 14)
    *billing_urls,
    *newsletter_urls,
    *support_urls,
]

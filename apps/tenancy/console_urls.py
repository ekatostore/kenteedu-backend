from django.urls import path

from . import console_views as views
from . import sender_id_views as sender

urlpatterns = [
    path("schools/", views.SchoolListView.as_view(), name="schools"),
    path("schools/options/", views.SchoolFormOptionsView.as_view(), name="school-options"),
    path(
        "schools/check-subdomain/",
        views.SubdomainCheckView.as_view(),
        name="school-check-subdomain",
    ),
    path("schools/<uuid:school_id>/", views.SchoolDetailView.as_view(), name="school"),
    path(
        "schools/<uuid:school_id>/provisioning/",
        views.ProvisioningView.as_view(),
        name="school-provisioning",
    ),
    path(
        "schools/<uuid:school_id>/provision/",
        views.ProvisioningView.as_view(),
        name="school-provision",
    ),
    path("schools/<uuid:school_id>/suspend/", views.SuspendView.as_view(), name="school-suspend"),
    path(
        "schools/<uuid:school_id>/reactivate/",
        views.ReactivateView.as_view(),
        name="school-reactivate",
    ),
    path(
        "schools/<uuid:school_id>/run-migration/",
        views.SchoolMigrateView.as_view(),
        name="school-migrate",
    ),
    path("sender-ids/", sender.SenderIdListView.as_view(), name="sender-ids"),
    path("sender-ids/summary/", sender.SenderIdSummaryView.as_view(), name="sender-ids-summary"),
    path(
        "sender-ids/<uuid:sender_id>/approve/",
        sender.SenderIdApproveView.as_view(),
        name="sender-id-approve",
    ),
    path(
        "sender-ids/<uuid:sender_id>/reject/",
        sender.SenderIdRejectView.as_view(),
        name="sender-id-reject",
    ),
    path(
        "sender-ids/<uuid:sender_id>/resume/",
        sender.SenderIdResumeView.as_view(),
        name="sender-id-resume",
    ),
    path("databases/", views.DatabaseListView.as_view(), name="databases"),
    path("databases/servers/", views.ServerListView.as_view(), name="database-servers"),
    path("databases/rollouts/", views.RolloutView.as_view(), name="rollouts"),
    path("databases/rollouts/latest/", views.LatestRolloutView.as_view(), name="rollout-latest"),
    path(
        "databases/rollouts/<int:rollout_id>/retry-failed/",
        views.RetryFailedView.as_view(),
        name="rollout-retry",
    ),
]

"""/api/v1/console/schools/<id>/support/…, admins/…, usage/ (support tools)."""

from django.urls import path

from . import views as v

urlpatterns = [
    path("schools/<uuid:school_id>/support/", v.SupportListView.as_view(), name="school-support"),
    *[
        path(
            f"schools/<uuid:school_id>/support/<uuid:session_id>/{action}/",
            v.SupportActionView.as_view(action_name=action),
            name=f"school-support-{action}",
        )
        for action in ("open", "end")
    ],
    path("schools/<uuid:school_id>/admins/", v.AdminsView.as_view(), name="school-admins"),
    path(
        "schools/<uuid:school_id>/admins/<uuid:account_id>/reset-password/",
        v.AdminResetView.as_view(),
        name="school-admin-reset",
    ),
    path("schools/<uuid:school_id>/usage/", v.UsageView.as_view(), name="school-usage"),
]

"""/api/v1/console/newsletters/… — KenteEdu's newsletters to school admins."""

from django.urls import path

from . import views as v
from .urls import ACTIONS

urlpatterns = [
    path("newsletters/", v.ConsoleList.as_view(), name="newsletters"),
    path("newsletters/options/", v.ConsoleOptions.as_view(), name="newsletters-options"),
    path("newsletters/preview/", v.ConsolePreview.as_view(), name="newsletters-preview"),
    path("newsletters/estimate/", v.ConsoleEstimate.as_view(), name="newsletters-estimate"),
    path("newsletters/images/", v.ConsoleImageUpload.as_view(), name="newsletters-image-upload"),
    path(
        "newsletters/unsubscribed/",
        v.ConsoleUnsubscribed.as_view(),
        name="newsletters-unsubscribed",
    ),
    path("newsletters/<uuid:newsletter_id>/", v.ConsoleDetail.as_view(), name="newsletter"),
    path(
        "newsletters/<uuid:newsletter_id>/recipients/",
        v.ConsoleRecipients.as_view(),
        name="newsletter-recipients",
    ),
    *[
        path(
            f"newsletters/<uuid:newsletter_id>/{action}/",
            v.ConsoleAction.as_view(action_name=action),
            name=f"newsletter-{action}",
        )
        for action in ACTIONS
    ],
]

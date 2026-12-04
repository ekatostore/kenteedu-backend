"""/api/v1/newsletters/… — a school's newsletters, plus the public pictures, unsubscribe
pages and Resend's webhook (on the API's own address)."""

from django.urls import path

from . import views as v

ACTIONS = ("send", "schedule", "unschedule", "test", "duplicate")

urlpatterns = [
    path("", v.SchoolList.as_view(), name="list"),
    path("options/", v.SchoolOptions.as_view(), name="options"),
    path("preview/", v.SchoolPreview.as_view(), name="preview"),
    path("estimate/", v.SchoolEstimate.as_view(), name="estimate"),
    path("images/", v.SchoolImageUpload.as_view(), name="image-upload"),
    path("unsubscribed/", v.SchoolUnsubscribed.as_view(), name="unsubscribed"),
    path("<uuid:newsletter_id>/", v.SchoolDetail.as_view(), name="detail"),
    path("<uuid:newsletter_id>/recipients/", v.SchoolRecipients.as_view(), name="recipients"),
    *[
        path(
            f"<uuid:newsletter_id>/{action}/",
            v.SchoolAction.as_view(action_name=action),
            name=action,
        )
        for action in ACTIONS
    ],
    # Public
    path("images/<str:scope>/<uuid:image_id>/", v.image_view, name="image"),
    path("unsubscribe/<str:token>/", v.UnsubscribeView.as_view(), name="unsubscribe"),
    path("resend/webhook/", v.ResendWebhookView.as_view(), name="resend-webhook"),
]

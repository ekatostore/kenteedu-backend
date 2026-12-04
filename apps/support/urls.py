"""A school's side of support sign-in: Settings → Support access, and arriving."""

from django.urls import path

from . import views as v

settings_ = [
    path("", v.SupportAccessView.as_view(), name="support-access"),
    *[
        path(
            f"<uuid:session_id>/{action}/",
            v.SupportAnswerView.as_view(action_name=action),
            name=f"support-{action}",
        )
        for action in ("approve", "decline", "end")
    ],
]

auth = [path("enter/", v.SupportEnterView.as_view(), name="support-enter")]

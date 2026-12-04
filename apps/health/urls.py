from django.urls import path

from . import views

urlpatterns = [
    path("visits/", views.VisitListView.as_view(), name="visits"),
    path("visits/<uuid:visit_id>/", views.VisitDetailView.as_view(), name="visit"),
    path("alerts/", views.AlertsView.as_view(), name="alerts"),
]

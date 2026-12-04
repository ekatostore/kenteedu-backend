from django.urls import path

from . import views

urlpatterns = [
    path("", views.IncidentListView.as_view(), name="incidents"),
    path("options/", views.OptionsView.as_view(), name="options"),
    path("types/", views.TypeListView.as_view(), name="types"),
    path("types/<uuid:type_id>/", views.TypeDetailView.as_view(), name="type"),
    path("<uuid:incident_id>/", views.IncidentDetailView.as_view(), name="incident"),
]

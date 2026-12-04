from django.urls import path

from . import views

urlpatterns = [
    path("", views.CampusListView.as_view(), name="campuses"),
    path("access/", views.AccessListView.as_view(), name="campus-access"),
    path(
        "access/<uuid:account_id>/", views.AccessDetailView.as_view(), name="campus-access-detail"
    ),
    path("<uuid:campus_id>/", views.CampusDetailView.as_view(), name="campus"),
    path("<uuid:campus_id>/classes/", views.CampusClassesView.as_view(), name="campus-classes"),
]

from django.urls import path

from . import views

urlpatterns = [
    path("", views.OverviewView.as_view(), name="hostel-overview"),
    path("mine/", views.FamilyView.as_view(), name="hostel-mine"),
    path("hostels/", views.HostelListView.as_view(), name="hostel-list"),
    path("hostels/<uuid:hostel_id>/", views.HostelDetailView.as_view(), name="hostel-detail"),
    path(
        "hostels/<uuid:hostel_id>/roll-call/",
        views.RollCallView.as_view(),
        name="hostel-roll-call",
    ),
    path("boarders/", views.BoarderListView.as_view(), name="hostel-boarders"),
    path(
        "boarders/<uuid:boarder_id>/",
        views.BoarderDetailView.as_view(),
        name="hostel-boarder-detail",
    ),
    path("exeats/", views.ExeatListView.as_view(), name="hostel-exeats"),
    path("exeats/<uuid:exeat_id>/", views.ExeatDetailView.as_view(), name="hostel-exeat-detail"),
    path(
        "exeats/<uuid:exeat_id>/<str:action>/",
        views.ExeatActionView.as_view(),
        name="hostel-exeat-action",
    ),
]

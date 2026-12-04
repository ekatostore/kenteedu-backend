from django.urls import path

from . import views

urlpatterns = [
    path("", views.OverviewView.as_view(), name="overview"),
    path("mine/", views.FamilyView.as_view(), name="mine"),
    path("vehicles/", views.VehicleListView.as_view(), name="vehicles"),
    path("vehicles/<uuid:vehicle_id>/", views.VehicleDetailView.as_view(), name="vehicle"),
    path("routes/", views.RouteListView.as_view(), name="routes"),
    path("routes/<uuid:route_id>/", views.RouteDetailView.as_view(), name="route"),
    path("routes/<uuid:route_id>/register/", views.RegisterView.as_view(), name="register"),
    path("riders/", views.RiderListView.as_view(), name="riders"),
    path("riders/<uuid:rider_id>/", views.RiderDetailView.as_view(), name="rider"),
]

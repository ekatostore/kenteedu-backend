from django.urls import path

from . import views

urlpatterns = [
    path("", views.OverviewView.as_view(), name="inventory-overview"),
    path("items/", views.ItemListView.as_view(), name="inventory-items"),
    path("items/<uuid:item_id>/", views.ItemDetailView.as_view(), name="inventory-item"),
    path("items/<uuid:item_id>/<str:kind>/", views.MoveView.as_view(), name="inventory-item-move"),
    path("movements/", views.MovementListView.as_view(), name="inventory-movements"),
    path(
        "movements/<uuid:movement_id>/charge/",
        views.ChargeView.as_view(),
        name="inventory-movement-charge",
    ),
    path("requests/", views.RequestListView.as_view(), name="inventory-requests"),
    path(
        "requests/<uuid:request_id>/<str:action>/",
        views.RequestActionView.as_view(),
        name="inventory-request-action",
    ),
    path("assets/", views.AssetListView.as_view(), name="inventory-assets"),
    path("assets/<uuid:asset_id>/", views.AssetDetailView.as_view(), name="inventory-asset"),
]

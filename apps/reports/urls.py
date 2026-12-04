from django.urls import path

from . import views as v

urlpatterns = [
    path("", v.CatalogueView.as_view(), name="catalogue"),
    path("scheduled/", v.ScheduleListView.as_view(), name="scheduled"),
    path("scheduled/<uuid:schedule_id>/", v.ScheduleDetailView.as_view(), name="schedule"),
    path("scheduled/<uuid:schedule_id>/send-now/", v.SendNowView.as_view(), name="send-now"),
    path("<slug:key>/", v.DownloadView.as_view(), name="download"),
]

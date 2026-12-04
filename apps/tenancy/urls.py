from django.urls import path

from .views import SchoolLookupView

app_name = "schools"

urlpatterns = [path("lookup/", SchoolLookupView.as_view(), name="lookup")]

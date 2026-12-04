from django.urls import path

from .views import OnboardingRequestCreateView

app_name = "onboarding"

urlpatterns = [
    path("requests/", OnboardingRequestCreateView.as_view(), name="create-request"),
]

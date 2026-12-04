from django.apps import AppConfig


class DashboardsConfig(AppConfig):
    """No models: the dashboards read from the other apps."""

    name = "apps.dashboards"
    label = "dashboards"

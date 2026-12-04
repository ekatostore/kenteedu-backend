from django.urls import path

from . import views as v

urlpatterns = [
    path("settings/", v.SettingsView.as_view(), name="settings"),
    path("classes/", v.ClassListView.as_view(), name="classes"),
    path("classes/<uuid:class_id>/", v.ClassAttendanceView.as_view(), name="class"),
    path("register/", v.RegisterView.as_view(), name="register"),
    path("register/mark-all-present/", v.MarkAllPresentView.as_view(), name="mark-all-present"),
    path("history/", v.HistoryView.as_view(), name="history"),
    path("today/", v.TodayView.as_view(), name="today"),
    path("reports/", v.ReportView.as_view(), name="reports"),
    path("reports/export/", v.ReportExportView.as_view(), name="reports-export"),
    path("students/<uuid:student_id>/", v.StudentAttendanceView.as_view(), name="student"),
]

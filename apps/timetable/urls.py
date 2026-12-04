from django.urls import path

from . import views as v

urlpatterns = [
    path("school-day/", v.SchoolDayView.as_view(), name="school-day"),
    path("overview/", v.OverviewView.as_view(), name="overview"),
    path("today/", v.TodayView.as_view(), name="today"),
    path("classes/<uuid:class_id>/", v.ClassTimetableView.as_view(), name="class"),
    path("classes/<uuid:class_id>/edit/", v.EditView.as_view(), name="edit"),
    path("classes/<uuid:class_id>/lessons/", v.LessonListView.as_view(), name="lessons"),
    path("classes/<uuid:class_id>/auto-fill/", v.AutoFillView.as_view(), name="auto-fill"),
    path("classes/<uuid:class_id>/clear/", v.ClearView.as_view(), name="clear"),
    path("classes/<uuid:class_id>/publish/", v.PublishView.as_view(), name="publish"),
    path("classes/<uuid:class_id>/discard/", v.DiscardView.as_view(), name="discard"),
    path("lessons/<int:lesson_id>/", v.LessonDetailView.as_view(), name="lesson"),
    path("teachers/<uuid:staff_id>/", v.TeacherTimetableView.as_view(), name="teacher"),
    path("pdf/", v.PdfView.as_view(), name="pdf"),
]

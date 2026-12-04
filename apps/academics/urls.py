from django.urls import path

from . import calendar_views as calendar
from . import closing_views as closing
from . import views as v

urlpatterns = [
    path("calendar/", v.CalendarView.as_view(), name="calendar"),
    path("years/", v.YearListView.as_view(), name="years"),
    path("years/<uuid:year_id>/", v.YearDetailView.as_view(), name="year"),
    path("years/<uuid:year_id>/make-current/", v.MakeCurrentView.as_view(), name="year-current"),
    path("events/", calendar.CalendarView.as_view(), name="events"),
    path("events/<uuid:event_id>/", calendar.EventDetailView.as_view(), name="event"),
    path("terms/<uuid:term_id>/close/", closing.CloseTermView.as_view(), name="term-close"),
    path("terms/<uuid:term_id>/reopen/", closing.ReopenTermView.as_view(), name="term-reopen"),
    path("grading/presets/", v.PresetListView.as_view(), name="grading-presets"),
    path("grading/scales/", v.ScaleListView.as_view(), name="scales"),
    path("grading/scales/<uuid:scale_id>/", v.ScaleDetailView.as_view(), name="scale"),
    path("levels/", v.LevelListView.as_view(), name="levels"),
    path("levels/template/", v.LevelTemplateView.as_view(), name="levels-template"),
    path("levels/reorder/", v.LevelReorderView.as_view(), name="levels-reorder"),
    path("levels/<uuid:level_id>/", v.LevelDetailView.as_view(), name="level"),
    path("classes/", v.ClassListView.as_view(), name="classes"),
    path("classes/<uuid:class_id>/", v.ClassDetailView.as_view(), name="class"),
    path("staff-options/", v.StaffOptionsView.as_view(), name="staff-options"),
    path("departments/", v.DepartmentListView.as_view(), name="departments"),
    path("departments/<uuid:department_id>/", v.DepartmentDetailView.as_view(), name="department"),
]

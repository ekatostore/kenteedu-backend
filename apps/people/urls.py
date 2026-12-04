from django.urls import path

from . import views as v
from . import yearend_views as yearend

urlpatterns = [
    # Students
    path("students/", v.StudentListView.as_view(), name="students"),
    path("students/stats/", v.StudentStatsView.as_view(), name="student-stats"),
    path("students/export/", v.StudentExportView.as_view(), name="student-export"),
    path("students/class-options/", v.ClassOptionsView.as_view(), name="class-options"),
    path("students/import/template/", v.ImportTemplateView.as_view(), name="import-template"),
    path("students/import/", v.ImportUploadView.as_view(), name="import-upload"),
    path("students/import/<uuid:import_id>/", v.ImportDetailView.as_view(), name="import"),
    path("students/import/<uuid:import_id>/run/", v.ImportRunView.as_view(), name="import-run"),
    path("students/<uuid:student_id>/", v.StudentDetailView.as_view(), name="student"),
    path("students/<uuid:student_id>/leave/", v.StudentLeaveView.as_view(), name="student-leave"),
    path("students/<uuid:student_id>/photo/", v.StudentPhotoView.as_view(), name="student-photo"),
    path(
        "students/<uuid:student_id>/restore/",
        v.StudentRestoreView.as_view(),
        name="student-restore",
    ),
    path(
        "students/<uuid:student_id>/guardians/",
        v.StudentGuardiansView.as_view(),
        name="student-guardians",
    ),
    path(
        "students/<uuid:student_id>/guardians/<int:link_id>/",
        v.StudentGuardianDetailView.as_view(),
        name="student-guardian",
    ),
    # Guardians
    path("students/promotion/", yearend.PromotionView.as_view(), name="promotion"),
    path("students/promotion/marks/", yearend.PromotionMarksView.as_view(), name="promotion-marks"),
    path(
        "students/promotion/<uuid:run_id>/",
        yearend.PromotionRunView.as_view(),
        name="promotion-run",
    ),
    path(
        "students/promotion/<uuid:run_id>/undo/",
        yearend.PromotionUndoView.as_view(),
        name="promotion-undo",
    ),
    path("students/id-cards/", yearend.IdCardsView.as_view(), name="id-cards"),
    path("students/id-cards/check/", yearend.CheckCardView.as_view(), name="id-card-check"),
    path("guardians/", v.GuardianListView.as_view(), name="guardians"),
    path("guardians/stats/", v.GuardianStatsView.as_view(), name="guardian-stats"),
    path("guardians/invite/", v.GuardianInviteView.as_view(), name="guardian-invite"),
    path("guardians/export/", v.GuardianExportView.as_view(), name="guardian-export"),
    path("guardians/<uuid:guardian_id>/", v.GuardianDetailView.as_view(), name="guardian"),
    # Staff
    path("staff/", v.StaffListView.as_view(), name="staff"),
    path("staff/counts/", v.StaffCountsView.as_view(), name="staff-counts"),
    path("staff/export/", v.StaffExportView.as_view(), name="staff-export"),
    path("staff/<uuid:staff_id>/", v.StaffDetailView.as_view(), name="staff-member"),
    path("staff/<uuid:staff_id>/status/", v.StaffStatusView.as_view(), name="staff-status"),
    path("staff/<uuid:staff_id>/photo/", v.StaffPhotoView.as_view(), name="staff-photo"),
    path("staff/<uuid:staff_id>/account/", v.StaffAccountView.as_view(), name="staff-account"),
    # Subjects & teaching assignments
    path("subjects/", v.SubjectListView.as_view(), name="subjects"),
    path("subjects/template/", v.SubjectTemplateView.as_view(), name="subjects-template"),
    path("subjects/assignments/", v.AssignmentListView.as_view(), name="assignments"),
    path("subjects/teachers/", v.TeacherOptionsView.as_view(), name="teacher-options"),
    path("subjects/<uuid:subject_id>/", v.SubjectDetailView.as_view(), name="subject"),
]

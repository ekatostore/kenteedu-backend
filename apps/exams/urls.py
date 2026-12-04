from django.urls import path

from . import views as v

urlpatterns = [
    path("settings/", v.SettingsView.as_view(), name="settings"),
    path("options/", v.OptionsView.as_view(), name="options"),
    path("assessments/", v.AssessmentListView.as_view(), name="assessments"),
    path("assessments/<uuid:assessment_id>/", v.AssessmentDetailView.as_view(), name="assessment"),
    path("assessments/<uuid:assessment_id>/papers/", v.PaperListView.as_view(), name="papers"),
    path(
        "assessments/<uuid:assessment_id>/publish-timetable/",
        v.PublishTimetableView.as_view(),
        name="publish-timetable",
    ),
    path("papers/<uuid:paper_id>/", v.PaperDetailView.as_view(), name="paper"),
    path("gradebook/", v.GradebookView.as_view(), name="gradebook"),
    path("gradebook/classes/", v.GradebookClassesView.as_view(), name="gradebook-classes"),
    path("gradebook/submit/", v.GradebookSubmitView.as_view(), name="gradebook-submit"),
    path("gradebook/import/", v.GradebookImportView.as_view(), name="gradebook-import"),
    path("gradebook/export/", v.GradebookExportView.as_view(), name="gradebook-export"),
    path("progress/", v.ProgressView.as_view(), name="progress"),
    path("approval/", v.ApprovalView.as_view(), name="approval"),
    path("approval/approve/", v.ApproveView.as_view(), name="approve"),
    path("approval/remind/", v.RemindView.as_view(), name="remind"),
    path("approval/<uuid:sheet_id>/return/", v.ReturnView.as_view(), name="return"),
    path("report-cards/", v.ReportCardListView.as_view(), name="report-cards"),
    path("report-cards/mine/", v.MyReportCardsView.as_view(), name="my-report-cards"),
    path("report-cards/pdf/", v.ClassPdfView.as_view(), name="class-pdf"),
    path("report-cards/publish/", v.PublishView.as_view(), name="publish"),
    path("report-cards/unpublish/", v.UnpublishView.as_view(), name="unpublish"),
    path("report-cards/<uuid:student_id>/", v.ReportCardView.as_view(), name="report-card"),
    path(
        "report-cards/<uuid:student_id>/pdf/", v.ReportCardPdfView.as_view(), name="report-card-pdf"
    ),
]

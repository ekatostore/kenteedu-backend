from django.urls import path

from . import views

urlpatterns = [
    path("", views.DocumentListView.as_view(), name="documents"),
    path("options/", views.OptionsView.as_view(), name="documents-options"),
    path("folders/", views.FolderListView.as_view(), name="documents-folders"),
    path("folders/<uuid:folder_id>/", views.FolderDetailView.as_view(), name="documents-folder"),
    path("<uuid:document_id>/", views.DocumentDetailView.as_view(), name="document"),
    path("<uuid:document_id>/download/", views.DownloadView.as_view(), name="document-download"),
    path("<uuid:document_id>/review/", views.ReviewView.as_view(), name="document-review"),
]

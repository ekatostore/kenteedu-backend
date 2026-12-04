from django.urls import path

from . import views

urlpatterns = [
    path("", views.NoteListView.as_view(), name="notes"),
    path("options/", views.OptionsView.as_view(), name="options"),
    path("overview/", views.OverviewView.as_view(), name="overview"),
    path("settings/", views.SettingsView.as_view(), name="settings"),
    path("<uuid:note_id>/", views.NoteDetailView.as_view(), name="note"),
    path("<uuid:note_id>/submit/", views.SubmitView.as_view(), name="submit"),
    path("<uuid:note_id>/approve/", views.ApproveView.as_view(), name="approve"),
    path("<uuid:note_id>/return/", views.ReturnView.as_view(), name="return"),
    path("<uuid:note_id>/copy/", views.CopyView.as_view(), name="copy"),
]

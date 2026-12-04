from django.urls import path

from . import views

urlpatterns = [
    path("", views.OverviewView.as_view(), name="overview"),
    path("books/", views.BookListView.as_view(), name="books"),
    path("books/<uuid:book_id>/", views.BookDetailView.as_view(), name="book"),
    path("books/<uuid:book_id>/copies/", views.CopiesView.as_view(), name="copies"),
    path("copies/find/", views.CopyView.as_view(), name="find-copy"),
    path("copies/<uuid:copy_id>/", views.CopyDetailView.as_view(), name="copy"),
    path("borrowers/", views.BorrowersView.as_view(), name="borrowers"),
    path("loans/", views.LoanListView.as_view(), name="loans"),
    path("loans/return/", views.ReturnByNumberView.as_view(), name="return-by-number"),
    path("loans/<uuid:loan_id>/return/", views.ReturnView.as_view(), name="return"),
    path("loans/<uuid:loan_id>/renew/", views.RenewView.as_view(), name="renew"),
    path("loans/<uuid:loan_id>/lost/", views.LostView.as_view(), name="lost"),
    path("settings/", views.SettingsView.as_view(), name="settings"),
]

"""/api/v1/console/billing/… (02/07, 02/08, 02/14)."""

from django.urls import path

from . import console_views as v

urlpatterns = [
    path("billing/pricing/", v.PricingView.as_view(), name="billing-pricing"),
    path("billing/plans/", v.PlanCreateView.as_view(), name="billing-plans"),
    path("billing/addons/", v.AddOnListView.as_view(), name="billing-addons"),
    path("billing/addons/<uuid:addon_id>/", v.AddOnDetailView.as_view(), name="billing-addon"),
    path("billing/invoices/", v.InvoiceListView.as_view(), name="billing-invoices"),
    path("billing/invoices/export/", v.InvoiceExportView.as_view(), name="billing-export"),
    path(
        "billing/invoices/send-reminders/",
        v.SendRemindersView.as_view(),
        name="billing-send-reminders",
    ),
    path("billing/invoices/<str:number>/", v.InvoiceDetailView.as_view(), name="billing-invoice"),
    path(
        "billing/invoices/<str:number>/payments/",
        v.RecordPaymentView.as_view(),
        name="billing-record-payment",
    ),
    path("billing/invoices/<str:number>/remind/", v.RemindView.as_view(), name="billing-remind"),
    path("billing/invoices/<str:number>/void/", v.VoidView.as_view(), name="billing-void"),
    path("billing/invoices/<str:number>/pdf/", v.InvoicePdfView.as_view(), name="billing-pdf"),
    path("billing/payments/", v.PaymentListView.as_view(), name="billing-payments"),
    path(
        "billing/payments/<uuid:payment_id>/reverse/",
        v.ReversePaymentView.as_view(),
        name="billing-reverse",
    ),
    path(
        "billing/payments/<uuid:payment_id>/proof/",
        v.PaymentProofView.as_view(),
        name="billing-proof",
    ),
    path("billing/subscriptions/", v.SubscriptionListView.as_view(), name="billing-subscriptions"),
    path(
        "billing/subscriptions/<uuid:school_id>/",
        v.SubscriptionDetailView.as_view(),
        name="billing-subscription",
    ),
    path(
        "billing/subscriptions/<uuid:school_id>/addons/",
        v.SchoolAddOnView.as_view(),
        name="billing-school-addons",
    ),
    path(
        "billing/subscriptions/<uuid:school_id>/addons/<int:row_id>/",
        v.SchoolAddOnDetailView.as_view(),
        name="billing-school-addon",
    ),
    path(
        "billing/subscriptions/<uuid:school_id>/extend/",
        v.ExtendView.as_view(),
        name="billing-extend",
    ),
    path("billing/renewals/", v.RenewalsView.as_view(), name="billing-renewals"),
]

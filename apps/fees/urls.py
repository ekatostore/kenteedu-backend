from django.urls import path

from . import views as v

urlpatterns = [
    path("overview/", v.OverviewView.as_view(), name="overview"),
    path("terms/", v.TermListView.as_view(), name="terms"),
    path("structures/", v.StructureListView.as_view(), name="structures"),
    path("structures/<uuid:structure_id>/", v.StructureDetailView.as_view(), name="structure"),
    path(
        "structures/<uuid:structure_id>/copy/", v.StructureCopyView.as_view(), name="structure-copy"
    ),
    path("opt-ins/", v.OptInView.as_view(), name="opt-ins"),
    path("discounts/", v.DiscountListView.as_view(), name="discounts"),
    path("discounts/<uuid:discount_id>/", v.DiscountDetailView.as_view(), name="discount"),
    path(
        "discounts/<uuid:discount_id>/approve/",
        v.DiscountApproveView.as_view(),
        name="discount-approve",
    ),
    path("invoices/", v.InvoiceListView.as_view(), name="invoices"),
    path("invoices/export/", v.InvoiceExportView.as_view(), name="invoices-export"),
    path("invoices/preview/", v.InvoicePreviewView.as_view(), name="invoices-preview"),
    path("invoices/generate/", v.InvoiceGenerateView.as_view(), name="invoices-generate"),
    path("invoices/<uuid:invoice_id>/", v.InvoiceDetailView.as_view(), name="invoice"),
    path("invoices/<uuid:invoice_id>/pdf/", v.InvoicePdfView.as_view(), name="invoice-pdf"),
    path(
        "invoices/<uuid:invoice_id>/cancel/", v.InvoiceCancelView.as_view(), name="invoice-cancel"
    ),
    path(
        "invoices/<uuid:invoice_id>/remind/", v.InvoiceRemindView.as_view(), name="invoice-remind"
    ),
    path("invoices/<uuid:invoice_id>/plan/", v.InvoicePlanView.as_view(), name="invoice-plan"),
    path("invoices/<uuid:invoice_id>/pay-online/", v.PayOnlineView.as_view(), name="pay-online"),
    path("online/<str:reference>/verify/", v.OnlineVerifyView.as_view(), name="online-verify"),
    path("payments/", v.PaymentListView.as_view(), name="payments"),
    path("payments/export/", v.PaymentExportView.as_view(), name="payments-export"),
    path("payments/<uuid:payment_id>/", v.PaymentDetailView.as_view(), name="payment"),
    path("payments/<uuid:payment_id>/receipt/", v.ReceiptView.as_view(), name="receipt"),
    path(
        "payments/<uuid:payment_id>/resend/", v.ResendReceiptView.as_view(), name="receipt-resend"
    ),
    path(
        "payments/<uuid:payment_id>/reverse/",
        v.PaymentReverseView.as_view(),
        name="payment-reverse",
    ),
    path("defaulters/", v.DefaulterListView.as_view(), name="defaulters"),
    path("defaulters/export/", v.DefaulterExportView.as_view(), name="defaulters-export"),
    path("defaulters/remind/", v.DefaulterRemindView.as_view(), name="defaulters-remind"),
    path("children/", v.ChildrenFeesView.as_view(), name="children"),
]

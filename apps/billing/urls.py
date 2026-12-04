"""/api/v1/billing/… on a school's address, plus the Paystack webhook (platform address)."""

from django.urls import path

from . import views as v

urlpatterns = [
    path("", v.BillingView.as_view(), name="page"),
    path("quote/", v.QuoteView.as_view(), name="quote"),
    path("checkout/", v.CheckoutView.as_view(), name="checkout"),
    path("checkout/<str:reference>/verify/", v.CheckoutVerifyView.as_view(), name="verify"),
    path("plan/", v.SwitchPlanView.as_view(), name="switch-plan"),
    path("details/", v.BillingDetailsView.as_view(), name="details"),
    path("invoices/<str:number>/pdf/", v.InvoicePdfView.as_view(), name="invoice-pdf"),
    path("paystack/webhook/", v.paystack_webhook, name="paystack-webhook"),
]

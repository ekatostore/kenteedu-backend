from django.contrib import admin

from .models import AddOn, BillingPolicy, Checkout, Invoice, InvoiceLine, Payment


class LineInline(admin.TabularInline):
    model = InvoiceLine
    extra = 0
    readonly_fields = ["kind", "description", "quantity", "unit_price", "amount"]
    can_delete = False


@admin.register(Invoice)
class InvoiceAdmin(admin.ModelAdmin):
    list_display = [
        "number",
        "school",
        "kind",
        "period_label",
        "total",
        "amount_paid",
        "due_on",
        "state",
    ]
    list_filter = ["state", "kind"]
    search_fields = ["number", "school__name", "school__slug"]
    inlines = [LineInline]
    readonly_fields = ["amount_paid"]


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = [
        "receipt_number",
        "invoice",
        "amount",
        "method",
        "reference",
        "source",
        "state",
        "received_on",
    ]
    list_filter = ["state", "method", "source"]
    search_fields = ["receipt_number", "reference", "invoice__number"]
    exclude = ["proof"]


@admin.register(Checkout)
class CheckoutAdmin(admin.ModelAdmin):
    list_display = ["reference", "school", "amount", "method", "status", "created_at"]
    list_filter = ["status", "method"]
    search_fields = ["reference"]


admin.site.register(AddOn)
admin.site.register(BillingPolicy)

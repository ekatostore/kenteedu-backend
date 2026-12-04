"""Platform billing (Phase 14): what KenteEdu charges schools. Platform database only.

Plans and subscriptions are in apps.tenancy (they predate this app). See
docs/phase-14-billing.md.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.core.models import BaseModel, TimeStampedModel

from . import rules

MONEY = {"max_digits": 12, "decimal_places": 2}


class BillingPolicy(TimeStampedModel):
    """One row (pk=1): what happens after the grace period, and what invoices say."""

    after_grace = models.CharField(
        max_length=10, choices=list(rules.AFTER_GRACE.items()), default="read_only"
    )
    send_reminders = models.BooleanField(default=True)  # 14, 7 and 1 days before renewal
    company_address = models.CharField(max_length=200, blank=True)
    # Shown on invoices and when a school picks "Bank transfer (invoice)".
    bank_details = models.TextField(blank=True)
    # [{"name": "VAT", "percent": "15.00"}]. Empty: no tax lines (not VAT-registered).
    tax_lines = models.JSONField(default=list, blank=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        verbose_name_plural = "billing policy"

    @classmethod
    def current(cls) -> "BillingPolicy":
        policy, _ = cls.objects.get_or_create(pk=1)
        return policy

    def taxes(self) -> list[tuple[str, str]]:
        return [
            (str(t.get("name", "")).strip(), str(t.get("percent", "0")))
            for t in self.tax_lines or []
            if str(t.get("name", "")).strip()
        ]


class AddOn(BaseModel):
    name = models.CharField(max_length=80)  # "Extra SMS bundle · 5,000"
    price = models.DecimalField(**MONEY)
    price_is_minimum = models.BooleanField(default=False)  # "From GH₵ 1,500"
    charge = models.CharField(max_length=6, choices=list(rules.ADDON_CHARGES.items()))
    applies_to = models.CharField(
        max_length=6, choices=list(rules.ADDON_APPLIES.items()), default="all"
    )
    sms_credits = models.PositiveIntegerField(default=0)  # an SMS bundle adds these
    is_active = models.BooleanField(default=True)
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["position", "name"]

    def __str__(self) -> str:
        return self.name

    DEFAULTS = (
        ("Extra SMS bundle · 5,000", 250, False, "once", "all", 5000),
        ("Extra storage · 50 GB", 120, False, "term", "all", 0),
        ("Custom domain", 300, False, "year", "all", 0),
        ("Data migration from old system", 1500, True, "once", "none", 0),
    )

    @classmethod
    def ensure_defaults(cls) -> None:
        if cls.all_objects.exists():
            return
        for position, (name, price, minimum, charge, applies, sms) in enumerate(cls.DEFAULTS):
            cls.objects.create(
                name=name,
                price=price,
                price_is_minimum=minimum,
                charge=charge,
                applies_to=applies,
                sms_credits=sms,
                position=position,
            )


class SubscriptionAddOn(TimeStampedModel):
    """An add-on a school has. Recurring ones go on every period invoice; a one-off goes on
    the next invoice and is then marked billed."""

    school = models.ForeignKey("tenancy.School", on_delete=models.CASCADE, related_name="addons")
    addon = models.ForeignKey(AddOn, on_delete=models.PROTECT, related_name="+")
    quantity = models.PositiveSmallIntegerField(default=1)
    billed_on = models.ForeignKey(
        "Invoice", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["created_at"]


class BillingProfile(TimeStampedModel):
    """Billing details (09/07). Empty fields fall back to the school's own contacts."""

    school = models.OneToOneField(
        "tenancy.School", on_delete=models.CASCADE, related_name="billing_profile"
    )
    contact_name = models.CharField(max_length=150, blank=True)
    contact_role = models.CharField(max_length=60, blank=True)  # "Accountant"
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=16, blank=True)  # E.164
    tax_id = models.CharField("TIN", max_length=30, blank=True)
    method = models.CharField(
        max_length=6, choices=list(rules.CHECKOUT_METHODS.items()), default="momo"
    )
    momo_network = models.CharField(max_length=10, choices=list(rules.NETWORKS.items()), blank=True)
    momo_number = models.CharField(max_length=16, blank=True)  # E.164


class Invoice(BaseModel):
    """KE-2026-0315. A subscription period, a trial (GH₵ 0), or hand-made (add-ons)."""

    class Kind(models.TextChoices):
        PERIOD = "period", "Subscription period"
        TRIAL = "trial", "Trial"
        CUSTOM = "custom", "Other charges"

    class State(models.TextChoices):
        OPEN = "open", "Open"
        VOID = "void", "Void"

    number = models.CharField(max_length=20, unique=True)
    school = models.ForeignKey("tenancy.School", on_delete=models.PROTECT, related_name="invoices")
    kind = models.CharField(max_length=6, choices=Kind.choices)
    plan = models.ForeignKey("tenancy.Plan", null=True, blank=True, on_delete=models.PROTECT)
    period_label = models.CharField(max_length=80, blank=True)  # "Term 1 · 2026/27"
    period_starts_on = models.DateField(null=True, blank=True)
    period_ends_on = models.DateField(null=True, blank=True)
    period_terms = models.PositiveSmallIntegerField(default=0)
    period_estimated = models.BooleanField(default=False)
    students = models.PositiveIntegerField(default=0)
    students_counted_on = models.DateField(null=True, blank=True)
    issued_on = models.DateField()
    due_on = models.DateField()
    grace_ends_on = models.DateField()
    subtotal = models.DecimalField(**MONEY, default=0)
    tax = models.DecimalField(**MONEY, default=0)
    credit = models.DecimalField(**MONEY, default=0)
    total = models.DecimalField(**MONEY, default=0)
    amount_paid = models.DecimalField(**MONEY, default=0)  # kept in step with payments
    state = models.CharField(max_length=5, choices=State.choices, default=State.OPEN)
    void_reason = models.CharField(max_length=300, blank=True)
    voided_at = models.DateTimeField(null=True, blank=True)
    replaced_by = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="replaces"
    )
    reminders_sent = models.JSONField(default=list, blank=True)  # [7, 1]: days before
    last_reminded_on = models.DateField(null=True, blank=True)
    grace_action_on = models.DateField(null=True, blank=True)  # the policy was applied
    # Billing details as they were when it was issued.
    billed_to = models.JSONField(default=dict, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["-issued_on", "-number"]
        indexes = [
            models.Index(fields=["state", "due_on"]),
            models.Index(fields=["school", "kind", "period_starts_on"]),
        ]
        constraints = [
            # One live invoice per school and period start: issuing twice is harmless.
            models.UniqueConstraint(
                fields=["school", "period_starts_on"],
                condition=Q(state="open") & Q(kind="period"),
                name="billing_one_open_invoice_per_period",
            ),
        ]

    def __str__(self) -> str:
        return self.number

    @property
    def balance(self):
        return max(rules.money(self.total) - rules.money(self.amount_paid), rules.ZERO)

    @property
    def is_paid(self) -> bool:
        return self.state == self.State.OPEN and self.amount_paid >= self.total


class InvoiceLine(models.Model):
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="lines")
    position = models.PositiveSmallIntegerField(default=0)
    kind = models.CharField(max_length=10)
    description = models.CharField(max_length=200)
    quantity = models.IntegerField(default=1)
    unit_price = models.DecimalField(**MONEY)
    amount = models.DecimalField(**MONEY)

    class Meta:
        ordering = ["position"]

    def __str__(self) -> str:
        return self.description


class InvoiceEvent(models.Model):
    """The invoice's History (02/14): issued and emailed, reminders, grace ended..."""

    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="events")
    kind = models.CharField(max_length=20)
    text = models.CharField(max_length=200)
    occurred_at = models.DateTimeField()
    by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["occurred_at", "id"]

    def __str__(self) -> str:
        return self.text


class Payment(BaseModel):
    class State(models.TextChoices):
        RECORDED = "recorded", "Recorded"
        REVERSED = "reversed", "Reversed"

    class Source(models.TextChoices):
        CONSOLE = "console", "Recorded by KenteEdu"
        PAYSTACK = "paystack", "Paystack"

    receipt_number = models.CharField(max_length=20, unique=True)  # KR-2026-0042
    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name="payments")
    school = models.ForeignKey("tenancy.School", on_delete=models.PROTECT, related_name="+")
    amount = models.DecimalField(**MONEY)
    received_on = models.DateField()
    method = models.CharField(max_length=6, choices=list(rules.METHODS.items()))
    network = models.CharField(max_length=10, choices=list(rules.NETWORKS.items()), blank=True)
    reference = models.CharField(max_length=80, blank=True)
    note = models.CharField(max_length=300, blank=True)
    source = models.CharField(max_length=8, choices=Source.choices, default=Source.CONSOLE)
    provider_fee = models.DecimalField(**MONEY, null=True, blank=True)  # Paystack's fee
    # Proof of payment (a bank slip or screenshot), kept here until a file store is chosen.
    proof_name = models.CharField(max_length=200, blank=True)
    proof_type = models.CharField(max_length=40, blank=True)
    proof = models.BinaryField(null=True, blank=True, editable=False)
    state = models.CharField(max_length=8, choices=State.choices, default=State.RECORDED)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    recorded_by_label = models.CharField(max_length=150, blank=True)  # a school's admin
    reversed_at = models.DateTimeField(null=True, blank=True)
    reversed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    reverse_reason = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-received_on", "-created_at"]
        constraints = [
            # A Mobile Money, bank or Paystack reference can't be recorded twice.
            models.UniqueConstraint(
                fields=["method", "reference"],
                condition=Q(state="recorded") & ~Q(reference=""),
                name="billing_reference_once",
            ),
        ]

    def __str__(self) -> str:
        return self.receipt_number


class Checkout(TimeStampedModel):
    """One Paystack payment attempt for an invoice (Mobile Money or card)."""

    class Status(models.TextChoices):
        PENDING = "pending", "Waiting for payment"
        PAID = "paid", "Paid"
        FAILED = "failed", "Failed"
        ABANDONED = "abandoned", "Abandoned"

    reference = models.CharField(max_length=60, unique=True)
    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name="checkouts")
    school = models.ForeignKey("tenancy.School", on_delete=models.CASCADE, related_name="+")
    amount = models.DecimalField(**MONEY)
    method = models.CharField(max_length=6)  # momo / card
    email = models.EmailField()
    authorization_url = models.URLField(max_length=500, blank=True)
    access_code = models.CharField(max_length=100, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    gateway_response = models.CharField(max_length=200, blank=True)
    payment = models.ForeignKey(
        Payment, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    started_by_label = models.CharField(max_length=150, blank=True)
    checked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["status", "created_at"])]

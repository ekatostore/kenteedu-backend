"""Fees, in each school's own database (TENANT_APP_LABELS). Money is DecimalField (GH₵, two
places).

- FeeStructure + FeeItem: what a term costs for some grade levels (08/11).
- FeeOptIn: a student taking an optional item (feeding, the school bus).
- Discount + DiscountMember: sibling / staff-child / early-payment rules and scholarships
  for chosen students (08/13).
- Invoice + InvoiceLine: a student's bill for a term (08/01, 08/12). Totals are kept on the
  invoice (total, paid) so lists and reports don't add up lines every time.
- Payment: money received against an invoice, with its receipt number (08/02). Reversed,
  never deleted.
- PaymentPlan: "Promised to pay" (08/14).
- Reminder: when a guardian was last reminded.
- OnlinePaymentSetup + OnlineCheckout: parents paying online through Paystack, settled to
  the school's own Paystack subaccount (apps.fees.services.online).
"""

from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.core.models import BaseModel, TimeStampedModel

from . import rules

MONEY = {"max_digits": 12, "decimal_places": 2}


class FeeStructure(BaseModel):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        ACTIVE = "active", "Active"

    name = models.CharField(max_length=80)
    term = models.ForeignKey(
        "academics.Term", on_delete=models.PROTECT, related_name="fee_structures"
    )
    levels = models.ManyToManyField("academics.GradeLevel", related_name="fee_structures")
    due_on = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=6, choices=Status.choices, default=Status.DRAFT)
    allow_part_payments = models.BooleanField(default=True)
    max_instalments = models.PositiveSmallIntegerField(null=True, blank=True)
    late_fee = models.DecimalField(**MONEY, null=True, blank=True)  # once, after the due date
    sibling_discount = models.BooleanField(default=True)  # apply the school's sibling rule
    # Multi-Campus: for one campus's classes only. Empty: every campus.
    campus = models.ForeignKey(
        "campuses.Campus", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["term", "name"]

    def __str__(self) -> str:
        return self.name


class FeeItem(TimeStampedModel):
    structure = models.ForeignKey(FeeStructure, on_delete=models.CASCADE, related_name="items")
    name = models.CharField(max_length=80)
    amount = models.DecimalField(**MONEY)
    required = models.BooleanField(default=True)
    who_pays = models.CharField(max_length=10, choices=list(rules.WHO_PAYS.items()), default="all")
    is_tuition = models.BooleanField(default=False)  # for "tuition only" discounts
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["position", "id"]


class FeeOptIn(TimeStampedModel):
    """A student takes an optional item. Kept by item name so it carries across terms."""

    student = models.ForeignKey(
        "people.Student", on_delete=models.CASCADE, related_name="fee_opt_ins"
    )
    item_name = models.CharField(max_length=80)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["student", "item_name"], name="fees_opt_in_once")
        ]


class Discount(BaseModel):
    class Kind(models.TextChoices):
        PERCENT = "percent", "Percentage"
        FIXED = "fixed", "Fixed amount"

    name = models.CharField(max_length=80)
    rule = models.CharField(
        max_length=14, choices=list(rules.DISCOUNT_RULES.items()), default="manual"
    )
    kind = models.CharField(max_length=7, choices=Kind.choices, default=Kind.PERCENT)
    value = models.DecimalField(**MONEY)
    applies_to = models.CharField(
        max_length=7, choices=[("all", "All fees"), ("tuition", "Tuition only")], default="all"
    )
    from_term = models.ForeignKey(
        "academics.Term", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    until_term = models.ForeignKey(
        "academics.Term", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    early_until = models.DateField(null=True, blank=True)  # early payment: "before 15 Jan"
    needs_approval = models.BooleanField(default=False)  # it was made by someone who isn't
    # a School Admin, so a School Admin approves it (and each scholarship student)
    awaiting_approval = models.BooleanField(default=False)  # applies to nobody until approved
    approved_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["rule", "name"]

    def __str__(self) -> str:
        return self.name


class DiscountMember(TimeStampedModel):
    """A student on a scholarship or bursary. Approved straight away unless it needs the
    head teacher's approval."""

    discount = models.ForeignKey(Discount, on_delete=models.CASCADE, related_name="members")
    student = models.ForeignKey(
        "people.Student", on_delete=models.CASCADE, related_name="discounts"
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["discount", "student"], name="fees_discount_member_once"
            )
        ]


class Invoice(BaseModel):
    class State(models.TextChoices):
        ISSUED = "issued", "Issued"
        CANCELLED = "cancelled", "Cancelled"
        CARRIED = "carried", "Carried forward"  # its balance moved to a later invoice

    number = models.CharField(max_length=20, unique=True)
    student = models.ForeignKey("people.Student", on_delete=models.PROTECT, related_name="invoices")
    term = models.ForeignKey("academics.Term", on_delete=models.PROTECT, related_name="invoices")
    structure = models.ForeignKey(
        FeeStructure, null=True, blank=True, on_delete=models.SET_NULL, related_name="invoices"
    )
    class_name = models.CharField(max_length=60, blank=True)  # as it was when billed
    issued_on = models.DateField()
    due_on = models.DateField(null=True, blank=True)
    state = models.CharField(max_length=10, choices=State.choices, default=State.ISSUED)
    total = models.DecimalField(**MONEY, default=Decimal("0"))
    paid = models.DecimalField(**MONEY, default=Decimal("0"))
    carried_to = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="carried_from"
    )
    late_fee_added = models.BooleanField(default=False)
    sent_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["-issued_on", "-number"]
        constraints = [
            # One live invoice per student per term (generation can run twice safely).
            models.UniqueConstraint(
                fields=["student", "term"],
                condition=Q(deleted_at__isnull=True, state="issued"),
                name="fees_one_invoice_per_term",
            ),
        ]
        indexes = [models.Index(fields=["term", "state"]), models.Index(fields=["due_on"])]

    def __str__(self) -> str:
        return self.number

    @property
    def balance(self) -> Decimal:
        if self.state != self.State.ISSUED:
            return Decimal("0.00")
        return rules.money(self.total - self.paid)


class InvoiceLine(TimeStampedModel):
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="lines")
    description = models.CharField(max_length=120)
    amount = models.DecimalField(**MONEY)
    kind = models.CharField(max_length=10)  # item, discount, carried, late_fee, adjustment
    fee_item = models.ForeignKey(
        FeeItem, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    discount = models.ForeignKey(
        Discount, null=True, blank=True, on_delete=models.SET_NULL, related_name="lines"
    )

    class Meta:
        ordering = ["id"]


class Payment(BaseModel):
    class State(models.TextChoices):
        RECORDED = "recorded", "Recorded"
        REVERSED = "reversed", "Reversed"

    receipt_number = models.CharField(max_length=20, unique=True)
    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name="payments")
    student = models.ForeignKey("people.Student", on_delete=models.PROTECT, related_name="payments")
    amount = models.DecimalField(**MONEY)
    paid_on = models.DateField()
    method = models.CharField(max_length=6, choices=list(rules.METHODS.items()))
    network = models.CharField(max_length=10, choices=list(rules.NETWORKS.items()), blank=True)
    reference = models.CharField(max_length=60, blank=True)
    payer_phone = models.CharField(max_length=16, blank=True)
    note = models.CharField(max_length=300, blank=True)
    state = models.CharField(max_length=8, choices=State.choices, default=State.RECORDED)
    received_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    reversed_at = models.DateTimeField(null=True, blank=True)
    reversed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    reverse_reason = models.CharField(max_length=300, blank=True)
    online = models.BooleanField(default=False)  # paid by a parent through Paystack

    class Meta:
        ordering = ["-paid_on", "-created_at"]
        indexes = [models.Index(fields=["paid_on", "state"])]
        constraints = [
            # The same Mobile Money / bank reference can't be recorded twice.
            models.UniqueConstraint(
                fields=["method", "reference"],
                condition=Q(state="recorded") & ~Q(reference=""),
                name="fees_reference_once",
            ),
        ]

    def __str__(self) -> str:
        return self.receipt_number


class PaymentPlan(BaseModel):
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="plans")
    instalments = models.JSONField(default=list)  # [{"due_on": "2027-01-15", "amount": "500.00"}]
    note = models.CharField(max_length=300, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )


class Reminder(TimeStampedModel):
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="reminders")
    channel = models.CharField(max_length=6, default="sms")
    sent_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["-created_at"]


class OnlinePaymentSetup(TimeStampedModel):
    """One row (pk=1): where parents' online payments settle (Settings → Integrations)."""

    class Kind(models.TextChoices):
        MOMO = "mobile_money", "Mobile Money"
        BANK = "ghipss", "Bank account"

    enabled = models.BooleanField(default=False)
    subaccount_code = models.CharField(max_length=40, blank=True)
    kind = models.CharField(max_length=12, choices=Kind.choices, blank=True)
    bank_code = models.CharField(max_length=20, blank=True)
    bank_name = models.CharField(max_length=120, blank=True)
    account_number = models.CharField(max_length=30, blank=True)
    account_name = models.CharField(max_length=120, blank=True)  # as Paystack has it
    business_name = models.CharField(max_length=120, blank=True)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    def __str__(self) -> str:
        return f"{self.bank_name} {self.account_number}".strip() or "Online payments"


class OnlineCheckout(TimeStampedModel):
    """A parent's trip to Paystack's checkout for one invoice. Counted once verified."""

    class Status(models.TextChoices):
        PENDING = "pending", "Waiting"
        PAID = "paid", "Paid"
        FAILED = "failed", "Didn’t go through"
        ABANDONED = "abandoned", "Not finished"
        ATTENTION = "attention", "Paid, needs the fees office"

    reference = models.CharField(max_length=60, unique=True)
    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name="checkouts")
    amount = models.DecimalField(**MONEY)
    method = models.CharField(max_length=6)  # momo, card
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.PENDING, db_index=True
    )
    email = models.EmailField(blank=True)
    authorization_url = models.URLField(max_length=500, blank=True)
    started_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    payment = models.OneToOneField(
        Payment, null=True, blank=True, on_delete=models.SET_NULL, related_name="checkout"
    )
    paid_amount = models.DecimalField(**MONEY, null=True, blank=True)
    provider_fee = models.DecimalField(**MONEY, null=True, blank=True)
    gateway_response = models.CharField(max_length=200, blank=True)
    problem = models.CharField(max_length=300, blank=True)  # why it needs the fees office
    checked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return self.reference

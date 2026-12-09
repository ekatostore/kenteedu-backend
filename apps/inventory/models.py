import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.core.models import BaseModel, TimeStampedModel

MONEY = {"max_digits": 10, "decimal_places": 2}


class Item(BaseModel):
    name = models.CharField(max_length=120)
    category = models.CharField(max_length=60, blank=True)
    unit = models.CharField(max_length=20, default="pieces")
    code = models.CharField(max_length=30, blank=True)
    location = models.CharField(max_length=80, blank=True)
    reorder_level = models.PositiveIntegerField(default=0)
    quantity = models.IntegerField(default=0)
    price = models.DecimalField(**MONEY, null=True, blank=True)
    notes = models.CharField(max_length=300, blank=True)
    active = models.BooleanField(default=True)
    low_told_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name

    @property
    def low(self) -> bool:
        return self.reorder_level > 0 and self.quantity <= self.reorder_level


class StockRequest(BaseModel):
    class Status(models.TextChoices):
        WAITING = "waiting", "Waiting"
        ISSUED = "issued", "Issued"
        DECLINED = "declined", "Declined"
        CANCELLED = "cancelled", "Cancelled"

    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+"
    )
    staff = models.ForeignKey(
        "people.Staff", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    purpose = models.CharField(max_length=200, blank=True)
    needed_by = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=9, choices=Status.choices, default=Status.WAITING)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["-created_at"]


class RequestLine(TimeStampedModel):
    request = models.ForeignKey(StockRequest, on_delete=models.CASCADE, related_name="lines")
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="+")
    quantity = models.PositiveIntegerField()
    issued = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["id"]


class Movement(TimeStampedModel):
    class Kind(models.TextChoices):
        RECEIVED = "received", "Received"
        ISSUED = "issued", "Issued"
        RETURNED = "returned", "Returned"
        ADJUSTED = "adjusted", "Count adjustment"
        WRITTEN_OFF = "written_off", "Written off"

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="movements")
    kind = models.CharField(max_length=11, choices=Kind.choices)
    quantity = models.IntegerField()
    balance = models.IntegerField()
    date = models.DateField()
    student = models.ForeignKey(
        "people.Student", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    staff = models.ForeignKey(
        "people.Staff", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    other = models.CharField(max_length=100, blank=True)
    supplier = models.CharField(max_length=100, blank=True)
    unit_cost = models.DecimalField(**MONEY, null=True, blank=True)
    reference = models.CharField(max_length=60, blank=True)
    note = models.CharField(max_length=200, blank=True)
    request = models.ForeignKey(
        StockRequest, null=True, blank=True, on_delete=models.SET_NULL, related_name="movements"
    )
    charge = models.DecimalField(**MONEY, null=True, blank=True)
    charged_on_invoice = models.CharField(max_length=20, blank=True)
    by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["-date", "-id"]

    def __str__(self) -> str:
        return f"{self.item} · {self.quantity:+d}"


class Asset(BaseModel):
    class Condition(models.TextChoices):
        NEW = "new", "New"
        GOOD = "good", "Good"
        FAIR = "fair", "Fair"
        POOR = "poor", "Poor"
        BROKEN = "broken", "Broken"

    class Status(models.TextChoices):
        IN_USE = "in_use", "In use"
        IN_STORE = "in_store", "In store"
        REPAIR = "repair", "Away for repair"
        MISSING = "missing", "Missing"
        DISPOSED = "disposed", "Disposed of"

    tag = models.CharField(max_length=20)
    name = models.CharField(max_length=120)
    category = models.CharField(max_length=60, blank=True)
    serial_number = models.CharField(max_length=60, blank=True)
    location = models.CharField(max_length=80, blank=True)
    custodian = models.ForeignKey(
        "people.Staff", null=True, blank=True, on_delete=models.SET_NULL, related_name="assets"
    )
    condition = models.CharField(max_length=6, choices=Condition.choices, default=Condition.GOOD)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.IN_USE)
    purchased_on = models.DateField(null=True, blank=True)
    cost = models.DecimalField(**MONEY, null=True, blank=True)
    supplier = models.CharField(max_length=100, blank=True)
    warranty_until = models.DateField(null=True, blank=True)
    notes = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["tag"]
        constraints = [
            models.UniqueConstraint(
                fields=["tag"],
                condition=Q(deleted_at__isnull=True),
                name="inventory_asset_tag_unique",
            )
        ]

    def __str__(self) -> str:
        return f"{self.tag} · {self.name}"


class AssetLog(TimeStampedModel):
    asset = models.ForeignKey(Asset, on_delete=models.CASCADE, related_name="logs")
    text = models.CharField(max_length=200)
    by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["-created_at", "-id"]

"""Boarding houses, in each school's own database (the optional Hostel module).

A hostel (a boarding house: "Aggrey House") is for boys, girls or both, has a housemaster or
housemistress and other house staff (assistants, matrons), its rooms with their beds, and a
termly boarding fee (the fees invoices bill each boarder their hostel's fee). A boarder is a
student with a bed. An exeat lets a boarder leave the school for a while: the family is told
when it's granted, when the student leaves and when they're back, and a late return is
flagged. The house staff take a roll call each night.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.core.models import BaseModel, TimeStampedModel

MONEY = {"max_digits": 10, "decimal_places": 2}


class Hostel(BaseModel):
    class Gender(models.TextChoices):
        MALE = "male", "Boys"
        FEMALE = "female", "Girls"
        MIXED = "mixed", "Boys and girls"

    name = models.CharField(max_length=80)
    gender = models.CharField(max_length=6, choices=Gender.choices, default=Gender.MIXED)
    master = models.ForeignKey(  # housemaster or housemistress
        "people.Staff", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    staff = models.ManyToManyField("people.Staff", blank=True, related_name="hostels")
    fee = models.DecimalField(**MONEY, null=True, blank=True)  # per term
    notes = models.CharField(max_length=300, blank=True)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class Room(BaseModel):
    hostel = models.ForeignKey(Hostel, on_delete=models.CASCADE, related_name="rooms")
    name = models.CharField(max_length=40)  # "Room 4", "Dorm A"
    beds = models.PositiveSmallIntegerField(default=8)
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["position", "name"]

    def __str__(self) -> str:
        return self.name


class Boarder(BaseModel):
    student = models.ForeignKey("people.Student", on_delete=models.CASCADE, related_name="boarding")
    hostel = models.ForeignKey(Hostel, on_delete=models.PROTECT, related_name="boarders")
    room = models.ForeignKey(
        Room, null=True, blank=True, on_delete=models.SET_NULL, related_name="boarders"
    )
    bed = models.CharField(max_length=10, blank=True)  # "3", "12B"
    starts_on = models.DateField()
    ends_on = models.DateField(null=True, blank=True)  # the last night in the hostel

    class Meta:
        ordering = ["hostel__name", "room__position", "student__last_name"]
        constraints = [
            models.UniqueConstraint(
                fields=["student"],
                condition=Q(ends_on__isnull=True, deleted_at__isnull=True),
                name="hostel_one_open_bed_per_student",
            )
        ]

    def __str__(self) -> str:
        return f"{self.student} · {self.hostel}"


class Exeat(BaseModel):
    class Kind(models.TextChoices):
        WEEKEND = "weekend", "Weekend"
        FAMILY = "family", "Family matter"
        MEDICAL = "medical", "Medical"
        EVENT = "event", "School event"
        OTHER = "other", "Other"

    student = models.ForeignKey("people.Student", on_delete=models.CASCADE, related_name="exeats")
    hostel = models.ForeignKey(Hostel, on_delete=models.CASCADE, related_name="exeats")
    kind = models.CharField(max_length=8, choices=Kind.choices, default=Kind.WEEKEND)
    reason = models.CharField(max_length=200, blank=True)
    collected_by = models.CharField(max_length=100, blank=True)  # "Mother, Akosua Boateng"
    leaves_at = models.DateTimeField()
    due_back_at = models.DateTimeField()
    left_at = models.DateTimeField(null=True, blank=True)
    returned_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    granted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    late_told_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-leaves_at"]

    def __str__(self) -> str:
        return f"{self.student} · {self.leaves_at:%Y-%m-%d}"

    @property
    def status(self) -> str:
        if self.cancelled_at:
            return "cancelled"
        if self.returned_at:
            return "back"
        if self.left_at:
            return "out"
        return "granted"


class RollCall(TimeStampedModel):
    hostel = models.ForeignKey(Hostel, on_delete=models.CASCADE, related_name="roll_calls")
    date = models.DateField()
    taken_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    submitted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-date"]
        constraints = [
            models.UniqueConstraint(fields=["hostel", "date"], name="hostel_one_roll_call_a_night")
        ]


class RollMark(TimeStampedModel):
    class Status(models.TextChoices):
        PRESENT = "present", "Present"
        ABSENT = "absent", "Absent"
        EXEAT = "exeat", "On exeat"
        SICK_BAY = "sick_bay", "In the sick bay"

    roll_call = models.ForeignKey(RollCall, on_delete=models.CASCADE, related_name="marks")
    student = models.ForeignKey("people.Student", on_delete=models.CASCADE, related_name="+")
    status = models.CharField(max_length=8, choices=Status.choices)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["roll_call", "student"], name="hostel_one_mark_per_boarder"
            )
        ]

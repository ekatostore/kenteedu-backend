"""School transport, in each school's own database (the optional Transport module).

A route has a vehicle, a driver and an attendant (staff), its stops in order with their
pick-up and drop-off times, and a termly fare (and a one-way fare if the school sets one).
A rider is a student on a route, at a stop, both ways or one way; the bus fee follows the
riders (fees invoices bill each rider their route's fare). The driver or attendant takes a
boarding register on each trip (morning, afternoon); parents with the app are told.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.core.models import BaseModel, TimeStampedModel

MONEY = {"max_digits": 10, "decimal_places": 2}


class Vehicle(BaseModel):
    name = models.CharField(max_length=60)  # "Bus 1"
    registration = models.CharField(max_length=20, blank=True)  # "GR 1234-21"
    capacity = models.PositiveSmallIntegerField(default=30)
    notes = models.CharField(max_length=300, blank=True)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class Route(BaseModel):
    name = models.CharField(max_length=80)
    vehicle = models.ForeignKey(
        Vehicle, null=True, blank=True, on_delete=models.SET_NULL, related_name="routes"
    )
    driver = models.ForeignKey(
        "people.Staff", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    attendant = models.ForeignKey(
        "people.Staff", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    fare = models.DecimalField(**MONEY, null=True, blank=True)  # per term
    one_way_fare = models.DecimalField(**MONEY, null=True, blank=True)
    notes = models.CharField(max_length=300, blank=True)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class Stop(BaseModel):
    route = models.ForeignKey(Route, on_delete=models.CASCADE, related_name="stops")
    name = models.CharField(max_length=80)
    position = models.PositiveSmallIntegerField(default=0)
    pickup_at = models.TimeField(null=True, blank=True)  # morning
    dropoff_at = models.TimeField(null=True, blank=True)  # afternoon

    class Meta:
        ordering = ["position", "pickup_at"]

    def __str__(self) -> str:
        return self.name


class Rider(BaseModel):
    class Direction(models.TextChoices):
        BOTH = "both", "Both ways"
        MORNING = "morning", "Mornings only"
        AFTERNOON = "afternoon", "Afternoons only"

    student = models.ForeignKey("people.Student", on_delete=models.CASCADE, related_name="rides")
    route = models.ForeignKey(Route, on_delete=models.PROTECT, related_name="riders")
    stop = models.ForeignKey(
        Stop, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    direction = models.CharField(max_length=9, choices=Direction.choices, default=Direction.BOTH)
    starts_on = models.DateField()
    ends_on = models.DateField(null=True, blank=True)  # the last day on the bus

    class Meta:
        ordering = ["route__name", "stop__position", "student__last_name"]
        constraints = [
            models.UniqueConstraint(
                fields=["student"],
                condition=Q(ends_on__isnull=True, deleted_at__isnull=True),
                name="transport_one_open_ride_per_student",
            )
        ]

    def __str__(self) -> str:
        return f"{self.student} · {self.route}"


class BoardingRegister(TimeStampedModel):
    class Trip(models.TextChoices):
        MORNING = "morning", "Morning (to school)"
        AFTERNOON = "afternoon", "Afternoon (home)"

    route = models.ForeignKey(Route, on_delete=models.CASCADE, related_name="registers")
    date = models.DateField()
    trip = models.CharField(max_length=9, choices=Trip.choices)
    taken_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    submitted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-date", "trip"]
        constraints = [
            models.UniqueConstraint(
                fields=["route", "date", "trip"], name="transport_one_register_per_trip"
            )
        ]


class Boarding(TimeStampedModel):
    register = models.ForeignKey(BoardingRegister, on_delete=models.CASCADE, related_name="marks")
    student = models.ForeignKey("people.Student", on_delete=models.CASCADE, related_name="+")
    boarded = models.BooleanField()
    told_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["register", "student"], name="transport_one_mark_per_rider"
            )
        ]

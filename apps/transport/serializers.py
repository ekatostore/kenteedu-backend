from rest_framework import serializers

from apps.exams.serializers import PublicId, ref
from apps.people.models import Staff, Student

from .models import MONEY, BoardingRegister, Rider, Route, Stop, Vehicle


class VehicleSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=60, required=False)
    registration = serializers.CharField(max_length=20, required=False, allow_blank=True)
    capacity = serializers.IntegerField(min_value=1, max_value=120, required=False)
    notes = serializers.CharField(max_length=300, required=False, allow_blank=True)
    active = serializers.BooleanField(required=False)


class StopSerializer(serializers.Serializer):
    id = serializers.CharField(required=False, allow_blank=True)
    name = serializers.CharField(max_length=80)
    pickup_at = serializers.TimeField(required=False, allow_null=True)
    dropoff_at = serializers.TimeField(required=False, allow_null=True)


class RouteSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=80, required=False)
    vehicle = PublicId(Vehicle.objects.all(), required=False, allow_null=True)
    driver = PublicId(Staff.objects.all(), required=False, allow_null=True)
    attendant = PublicId(Staff.objects.all(), required=False, allow_null=True)
    fare = serializers.DecimalField(**MONEY, required=False, allow_null=True)
    one_way_fare = serializers.DecimalField(**MONEY, required=False, allow_null=True)
    notes = serializers.CharField(max_length=300, required=False, allow_blank=True)
    active = serializers.BooleanField(required=False)
    stops = StopSerializer(many=True, required=False)


class RiderInputSerializer(serializers.Serializer):
    student = PublicId(Student.objects.all())
    route = PublicId(Route.objects.all())
    stop = PublicId(Stop.objects.all(), required=False, allow_null=True)
    direction = serializers.ChoiceField(Rider.Direction.values, default=Rider.Direction.BOTH)
    starts_on = serializers.DateField(required=False)
    over_capacity = serializers.BooleanField(default=False)


class RiderUpdateSerializer(serializers.Serializer):
    route = PublicId(Route.objects.all(), required=False)
    stop = PublicId(Stop.objects.all(), required=False, allow_null=True)
    direction = serializers.ChoiceField(Rider.Direction.values, required=False)
    over_capacity = serializers.BooleanField(default=False)


class EndRideSerializer(serializers.Serializer):
    on = serializers.DateField(required=False)


class RegisterQuerySerializer(serializers.Serializer):
    date = serializers.DateField(required=False)
    trip = serializers.ChoiceField(BoardingRegister.Trip.values)


class MarkSerializer(serializers.Serializer):
    student = PublicId(Student.objects.all())
    boarded = serializers.BooleanField()


class RegisterInputSerializer(RegisterQuerySerializer):
    marks = MarkSerializer(many=True)
    submit = serializers.BooleanField(default=False)


def _hm(value) -> str | None:
    return value.strftime("%H:%M") if value else None


def person(staff) -> dict | None:
    if staff is None:
        return None
    return {"id": str(staff.public_id), "full_name": staff.full_name, "phone": staff.phone}


def vehicle_data(vehicle: Vehicle) -> dict:
    return {
        "id": str(vehicle.public_id),
        "name": vehicle.name,
        "registration": vehicle.registration,
        "capacity": vehicle.capacity,
        "notes": vehicle.notes,
        "active": vehicle.active,
    }


def stop_data(stop: Stop) -> dict:
    return {
        "id": str(stop.public_id),
        "name": stop.name,
        "pickup_at": _hm(stop.pickup_at),
        "dropoff_at": _hm(stop.dropoff_at),
    }


def route_data(route: Route, *, riders: int | None = None, stops: bool = False) -> dict:
    data = {
        "id": str(route.public_id),
        "name": route.name,
        "vehicle": vehicle_data(route.vehicle) if route.vehicle else None,
        "driver": person(route.driver),
        "attendant": person(route.attendant),
        "fare": f"{route.fare:.2f}" if route.fare is not None else None,
        "one_way_fare": f"{route.one_way_fare:.2f}" if route.one_way_fare is not None else None,
        "notes": route.notes,
        "active": route.active,
        "riders": riders,
    }
    if stops:
        data["stops"] = [stop_data(s) for s in route.stops.all()]
    return data


def rider_data(rider: Rider, *, classes: dict) -> dict:
    student = rider.student
    school_class = classes.get(student.pk)
    return {
        "id": str(rider.public_id),
        "student": {
            "id": str(student.public_id),
            "full_name": student.full_name,
            "admission_number": student.admission_number,
            "class_name": school_class.name if school_class else "",
        },
        "route": ref(rider.route, rider.route.name),
        "stop": stop_data(rider.stop) if rider.stop else None,
        "direction": rider.direction,
        "direction_label": rider.get_direction_display(),
        "starts_on": rider.starts_on,
        "ends_on": rider.ends_on,
    }

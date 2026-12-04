"""Transport: vehicles, routes and their stops, riders, the boarding register, and the bus
fee each rider pays.

Who does what:
- The transport office (whole-school staff whose role can edit transport: admins) keeps
  vehicles, routes, stops and riders.
- A route's driver and attendant take its boarding register each trip, and see its riders.
- Parents see their children's ride (route, stop, times, vehicle, driver) and are told in
  the app when their child boards; a child who doesn't board the bus home is a message
  worth an SMS (to the primary guardian if nobody has the app).
"""

from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Count, Q
from django.utils import timezone

from apps.audit.services import record_event
from apps.core.errors import ApiError, Conflict
from apps.people.models import Staff, Student
from apps.people.services.scope import students_for
from apps.tenancy.context import atomic

from .models import Boarding, BoardingRegister, Rider, Route, Stop, Vehicle

ROUTE_FIELDS = ("name", "vehicle", "driver", "attendant", "fare", "one_way_fare", "notes", "active")
VEHICLE_FIELDS = ("name", "registration", "capacity", "notes", "active")
EDIT_WINDOW_DAYS = 7


def denied(message: str) -> ApiError:
    return ApiError(message, code="permission_denied", status=403)


def short(day: date) -> str:
    return f"{day.day} {day:%b}"


# --- who ----------------------------------------------------------------------------------------


def manages(account) -> bool:
    whole = account.role.data_scope == "all" or account.role.is_system
    return whole and "edit" in account.permission_map().get("transport", [])


def crew_routes(account):
    """Routes this person drives or attends."""
    return Route.objects.filter(Q(driver__account=account) | Q(attendant__account=account))


def on_crew(account, route: Route) -> bool:
    return crew_routes(account).filter(pk=route.pk).exists()


def visible_routes(account):
    """The office: every route. Families: their children's. Drivers and attendants: the
    routes they work. Other whole-school staff (a head teacher looking): every route."""
    routes = Route.objects.select_related("vehicle", "driver", "attendant")
    if manages(account):
        return routes
    if account.role.data_scope in {"own_children", "self"}:
        return routes.filter(riders__student__in=students_for(account)).distinct()
    crew = crew_routes(account)
    if crew.exists() or account.role.key == "driver":
        return routes.filter(pk__in=crew.values("pk"))
    if account.role.data_scope == "all" or account.role.is_system:
        return routes
    return routes.none()


def open_riders(*, on: date | None = None):
    on = on or timezone.localdate()
    return Rider.objects.filter(starts_on__lte=on).filter(
        Q(ends_on__isnull=True) | Q(ends_on__gte=on)
    )


# --- vehicles and routes ------------------------------------------------------------------------


def save_vehicle(data: dict, *, vehicle: Vehicle | None = None, account, request=None) -> Vehicle:
    if not manages(account):
        raise denied("The transport office keeps the vehicles.")
    name = data.get("name", vehicle.name if vehicle else "").strip()
    if not name:
        raise ApiError("Give the vehicle a name.", code="invalid", extra={"name": ["Required."]})
    with atomic():
        vehicle = vehicle or Vehicle()
        for key in VEHICLE_FIELDS:
            if key in data:
                value = data[key]
                setattr(vehicle, key, value.strip() if isinstance(value, str) else value)
        vehicle.save()
        record_event(
            "transport.vehicle_saved",
            actor=account.user,
            target=vehicle,
            summary=vehicle.name,
            request=request,
        )
    return vehicle


def delete_vehicle(vehicle: Vehicle, *, account, request=None) -> None:
    if not manages(account):
        raise denied("The transport office keeps the vehicles.")
    with atomic():
        Route.objects.filter(vehicle=vehicle).update(vehicle=None)
        vehicle.delete(by=account.user)
        record_event(
            "transport.vehicle_deleted",
            actor=account.user,
            target=vehicle,
            summary=vehicle.name,
            request=request,
        )


def save_route(data: dict, *, route: Route | None = None, account, request=None) -> Route:
    if not manages(account):
        raise denied("The transport office keeps the routes.")
    name = data.get("name", route.name if route else "").strip()
    if not name:
        raise ApiError("Give the route a name.", code="invalid", extra={"name": ["Required."]})
    for key in ("fare", "one_way_fare"):
        if data.get(key) is not None and data[key] < 0:
            raise ApiError("A fare can’t be below zero.", code="invalid", extra={key: ["Check."]})
    with atomic():
        route = route or Route()
        for key in ROUTE_FIELDS:
            if key in data:
                value = data[key]
                setattr(route, key, value.strip() if isinstance(value, str) else value)
        route.save()
        if "stops" in data:
            set_stops(route, data["stops"])
        record_event(
            "transport.route_saved",
            actor=account.user,
            target=route,
            summary=route.name,
            request=request,
        )
    return route


def set_stops(route: Route, stops: list[dict]) -> None:
    """Replace a route's stops with this ordered list ({id?, name, pickup_at, dropoff_at}).
    Riders at a stop that's removed keep their route with no stop."""
    keep = []
    existing = {str(s.public_id): s for s in route.stops.all()}
    for position, item in enumerate(stops):
        name = (item.get("name") or "").strip()
        if not name:
            raise ApiError(
                "Every stop needs a name.", code="invalid", extra={"stops": ["Name each stop."]}
            )
        stop = existing.get(str(item.get("id") or "")) or Stop(route=route)
        stop.name = name[:80]
        stop.position = position
        stop.pickup_at = item.get("pickup_at")
        stop.dropoff_at = item.get("dropoff_at")
        stop.save()
        keep.append(stop.pk)
    for stop in route.stops.exclude(pk__in=keep):
        Rider.objects.filter(stop=stop).update(stop=None)
        stop.delete()


def delete_route(route: Route, *, account, request=None) -> None:
    if not manages(account):
        raise denied("The transport office keeps the routes.")
    if Rider.objects.filter(route=route).exists():
        raise Conflict(
            "This route has riders on record. Switch it off instead, so their history stays.",
            code="has_riders",
        )
    with atomic():
        route.delete(by=account.user)
        record_event(
            "transport.route_deleted",
            actor=account.user,
            target=route,
            summary=route.name,
            request=request,
        )


# --- riders -------------------------------------------------------------------------------------


def _check_stop(route: Route, stop: Stop | None) -> None:
    if stop is not None and stop.route_id != route.pk:
        raise ApiError(
            "That stop isn’t on this route.",
            code="invalid",
            extra={"stop": ["Choose a stop on the route."]},
        )


def _seats_left(route: Route, *, excluding: Rider | None = None) -> int | None:
    if route.vehicle is None:
        return None
    riding = open_riders().filter(route=route)
    if excluding is not None:
        riding = riding.exclude(pk=excluding.pk)
    return route.vehicle.capacity - riding.count()


def add_rider(account, student: Student, route: Route, data: dict, *, request=None) -> Rider:
    if not manages(account):
        raise denied("The transport office adds riders.")
    if student.status != Student.Status.ACTIVE:
        raise Conflict(f"{student.full_name} isn’t at the school now.", code="not_active")
    stop = data.get("stop")
    _check_stop(route, stop)
    if not route.active:
        raise Conflict("This route is switched off.", code="route_off")
    current = (
        Rider.objects.filter(student=student, ends_on__isnull=True).select_related("route").first()
    )
    if current is not None:
        raise Conflict(
            f"{student.full_name} already rides {current.route.name}. Move them instead.",
            code="already_riding",
            extra={"rider": str(current.public_id)},
        )
    left = _seats_left(route)
    if left is not None and left <= 0 and not data.get("over_capacity"):
        raise Conflict(
            f"{route.vehicle.name} has {route.vehicle.capacity} seats, all taken. Add anyway?",
            code="route_full",
        )
    with atomic():
        rider = Rider.objects.create(
            student=student,
            route=route,
            stop=stop,
            direction=data.get("direction", Rider.Direction.BOTH),
            starts_on=data.get("starts_on") or timezone.localdate(),
        )
        record_event(
            "transport.rider_added",
            actor=account.user,
            target=rider,
            summary=f"{student.full_name} · {route.name}",
            request=request,
        )
    return rider


def change_rider(account, rider: Rider, data: dict, *, request=None) -> Rider:
    """Change the stop or direction, or move to another route (the old ride ends today and a
    new one starts, so the history stays right)."""
    if not manages(account):
        raise denied("The transport office changes riders.")
    if rider.ends_on is not None:
        raise Conflict("This ride has ended.", code="ride_ended")
    route = data.get("route") or rider.route
    stop = data.get("stop", rider.stop if route.pk == rider.route_id else None)
    _check_stop(route, stop)
    today = timezone.localdate()
    with atomic():
        if route.pk != rider.route_id:
            left = _seats_left(route)
            if left is not None and left <= 0 and not data.get("over_capacity"):
                raise Conflict(
                    f"{route.vehicle.name} has {route.vehicle.capacity} seats, all taken. "
                    "Move anyway?",
                    code="route_full",
                )
            direction = data.get("direction", rider.direction)
            if rider.starts_on >= today:
                # It started today (or later): change it where it stands.
                rider.route, rider.stop, rider.direction = route, stop, direction
                rider.save()
            else:
                rider.ends_on = today - timedelta(days=1)
                rider.save(update_fields=["ends_on", "updated_at"])
                rider = Rider.objects.create(
                    student=rider.student,
                    route=route,
                    stop=stop,
                    direction=direction,
                    starts_on=today,
                )
        else:
            rider.stop = stop
            rider.direction = data.get("direction", rider.direction)
            rider.save()
        record_event(
            "transport.rider_changed",
            actor=account.user,
            target=rider,
            summary=f"{rider.student.full_name} · {route.name}",
            request=request,
        )
    return rider


def end_ride(account, rider: Rider, *, on: date | None = None, request=None) -> Rider:
    if not manages(account):
        raise denied("The transport office takes riders off.")
    if rider.ends_on is not None:
        raise Conflict("This ride has already ended.", code="ride_ended")
    with atomic():
        rider.ends_on = on or timezone.localdate()
        if rider.ends_on < rider.starts_on:
            rider.ends_on = rider.starts_on
        rider.save(update_fields=["ends_on", "updated_at"])
        record_event(
            "transport.rider_ended",
            actor=account.user,
            target=rider,
            summary=f"{rider.student.full_name} · {rider.route.name}",
            request=request,
        )
    return rider


def fare_for(rider: Rider) -> Decimal | None:
    """A rider's termly fare: the one-way fare for one-way riders when the route has one."""
    if rider.direction != Rider.Direction.BOTH and rider.route.one_way_fare is not None:
        return rider.route.one_way_fare
    return rider.route.fare


def riders_in_term(term, student_ids) -> dict:
    """student id → their fare (None: the fee structure's bus amount) for students riding at
    any time in the term. Used by fees invoices."""
    found = {}
    rides = (
        Rider.objects.select_related("route")
        .filter(student_id__in=list(student_ids), starts_on__lte=term.ends_on)
        .filter(Q(ends_on__isnull=True) | Q(ends_on__gte=term.starts_on))
        .order_by("starts_on")
    )
    for rider in rides:
        found[rider.student_id] = fare_for(rider)  # the latest ride in the term wins
    return found


# --- the boarding register ----------------------------------------------------------------------


def _expected(route: Route, day: date, trip: str):
    wanted = [Rider.Direction.BOTH, trip]
    return (
        open_riders(on=day)
        .filter(route=route, direction__in=wanted)
        .select_related("student", "stop")
        .order_by("stop__position", "student__last_name", "student__first_name")
    )


def _check_register(account, route: Route, day: date) -> None:
    if not (manages(account) or on_crew(account, route)):
        raise denied("The route’s driver or attendant takes its register.")
    today = timezone.localdate()
    if day > today:
        raise ApiError("A register can’t be for a day still to come.", code="invalid")
    if day < today - timedelta(days=EDIT_WINDOW_DAYS) and not manages(account):
        raise Conflict(
            "Registers older than a week can only be changed by the office.", code="too_old"
        )


def register(account, route: Route, day: date, trip: str) -> dict:
    """The riders expected on this trip, with their marks if it's been taken."""
    _check_register(account, route, day)
    found = BoardingRegister.objects.filter(route=route, date=day, trip=trip).first()
    marks = {m.student_id: m.boarded for m in found.marks.all()} if found else {}
    return {"register": found, "riders": list(_expected(route, day, trip)), "marks": marks}


def save_register(
    account, route: Route, day: date, trip: str, marks: dict, *, submit: bool, school=None
) -> BoardingRegister:
    """`marks`: student pk → boarded. Submitting tells the families (once per child and trip)."""
    _check_register(account, route, day)
    riders = {r.student_id: r for r in _expected(route, day, trip)}
    unknown = set(marks) - set(riders)
    if unknown:
        raise ApiError("Some of these students don’t ride this trip.", code="invalid")
    if submit and set(riders) - set(marks):
        raise ApiError("Mark every rider before you submit.", code="incomplete")
    with atomic():
        sheet, _ = BoardingRegister.objects.get_or_create(
            route=route, date=day, trip=trip, defaults={"taken_by": account.user}
        )
        for student_id, boarded in marks.items():
            Boarding.objects.update_or_create(
                register=sheet, student_id=student_id, defaults={"boarded": boarded}
            )
        if submit and sheet.submitted_at is None:
            sheet.submitted_at = timezone.now()
            sheet.taken_by = account.user
            sheet.save(update_fields=["submitted_at", "taken_by", "updated_at"])
        record_event(
            "transport.register_saved",
            actor=account.user,
            target=sheet,
            summary=f"{route.name} · {short(day)} {trip}",
        )
    if submit and day == timezone.localdate():
        _tell_families(school, sheet, riders)
    return sheet


def _tell_families(school, sheet: BoardingRegister, riders: dict) -> None:
    from apps.communication.services import notify as notifier
    from apps.notifications.events import BUS_BOARDING

    if school is None:
        return
    route = sheet.route
    for mark in sheet.marks.filter(told_at__isnull=True).select_related("student"):
        student = mark.student
        rider = riders.get(student.pk)
        stop = f" at {rider.stop.name}" if rider and rider.stop else ""
        sms = None
        if sheet.trip == BoardingRegister.Trip.MORNING:
            if not mark.boarded:
                continue  # a child not on the morning bus is usually at home: no message
            title = f"{student.first_name} boarded the bus to school"
            body = f"{route.name}{stop}, {timezone.localtime(sheet.submitted_at):%H:%M}."
        elif mark.boarded:
            title = f"{student.first_name} is on the bus home"
            body = f"{route.name}, getting off{stop or ' at their stop'}."
        else:
            title = f"{student.first_name} didn’t board the bus home"
            body = (
                f"{route.name}: {student.first_name} wasn’t on the bus this afternoon. "
                "Please call the school."
            )
            sms = (
                f"{school.name}: {student.first_name} {student.last_name} didn’t board the "
                "school bus home today. Please contact the school."
            )
        notifier.tell_family(
            school,
            BUS_BOARDING,
            student,
            title=title,
            body=body,
            link="/transport",
            dedupe=f"bus:{sheet.pk}:{student.pk}",
            sms_text=sms,
            purpose="transport.boarding",
        )
        Boarding.objects.filter(pk=mark.pk).update(told_at=timezone.now())


def summary(account=None) -> dict:
    """Routes and buses are the school's; riders the campuses in force (G4)."""
    riding = open_riders()
    if account is not None:
        from apps.campuses.services import limit_students

        riding = limit_students(account, riding, "student")
    return {
        "routes": Route.objects.filter(active=True).count(),
        "vehicles": Vehicle.objects.filter(active=True).count(),
        "riders": riding.count(),
        "seats": sum(v.capacity for v in Vehicle.objects.filter(active=True)),
    }


def rider_counts(routes) -> dict:
    return {
        r["route"]: r["n"]
        for r in open_riders().filter(route__in=routes).values("route").annotate(n=Count("pk"))
    }


def crew_staff():
    """Who can be a driver or attendant: active staff."""
    return Staff.objects.filter(status=Staff.Status.ACTIVE).order_by("last_name", "first_name")

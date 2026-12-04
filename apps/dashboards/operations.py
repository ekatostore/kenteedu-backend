"""Dashboard tiles for the optional modules (library, sick bay, discipline, bus, hostel,
store, documents): one small figure each, for the people who run that part of the school,
and, on a parent's dashboard, the chosen child's bus, boarding and library books.

Each tile: {key, label, value, detail, tone, link}. tone: "ok", "attention" or "alert".
A tile only appears when its module is on and the person may see it.
"""

from datetime import datetime, timedelta

from django.db.models import Q
from django.utils import timezone

from apps.campuses.services import limit_students


def _tile(key, label, value, detail="", *, tone="ok", link=""):
    return {
        "key": key,
        "label": label,
        "value": value,
        "detail": detail,
        "tone": tone,
        "link": link,
    }


def _plural(n: int, word: str, many: str | None = None) -> str:
    return f"{n} {word if n == 1 else (many or word + 's')}"


# --- the office -------------------------------------------------------------------------------


def _library(account):
    from apps.library import services

    if not services.desk(account):
        return None
    found = services.summary(account)
    overdue = found["overdue"]
    return _tile(
        "library",
        "Overdue books",
        overdue,
        f"{_plural(found['on_loan'], 'book')} on loan",
        tone="attention" if overdue else "ok",
        link="/library?tab=loans&show=overdue",
    )


def _health(account, now: datetime):
    from apps.health import services

    if not (services.whole(account) and services.records(account)):
        return None
    start = timezone.make_aware(datetime.combine(now.date(), datetime.min.time()))
    today = services.visible(account).filter(visited_at__gte=start).count()
    alerts = len(services.alerts(account))
    return _tile(
        "health",
        "Sick bay today",
        today,
        f"{_plural(alerts, 'student')} with health alerts",
        link="/health",
    )


def _discipline(account, now: datetime):
    from apps.discipline import services
    from apps.discipline.models import IncidentType

    if not services.manages(account):
        return None
    week = services.visible(account).filter(occurred_on__gte=now.date() - timedelta(days=6))
    serious = week.filter(incident_type__severity=IncidentType.Severity.SERIOUS).count()
    return _tile(
        "discipline",
        "Incidents this week",
        week.count(),
        f"{serious} serious" if serious else "None serious",
        tone="attention" if serious else "ok",
        link="/discipline",
    )


def _transport(account, now: datetime):
    from apps.transport import services
    from apps.transport.models import BoardingRegister, Rider, Route

    if not services.manages(account):
        return None
    day = now.date()
    riding = limit_students(account, services.open_riders(on=day), "student")
    trips = 0
    for route in Route.objects.filter(active=True):
        directions = set(riding.filter(route=route).values_list("direction", flat=True))
        if not directions:
            continue
        if directions & {Rider.Direction.BOTH, Rider.Direction.MORNING}:
            trips += 1
        if now.hour >= 12 and directions & {Rider.Direction.BOTH, Rider.Direction.AFTERNOON}:
            trips += 1
    taken = BoardingRegister.objects.filter(date=day, submitted_at__isnull=False).count()
    missing = max(0, trips - taken)
    return _tile(
        "transport",
        "Bus registers today",
        f"{min(taken, trips)} of {trips}",
        f"{_plural(riding.count(), 'rider')}",
        tone="attention" if missing and day.weekday() < 5 else "ok",
        link="/transport",
    )


def _hostel(account):
    from apps.hostel import services

    if not services.manages(account):
        return None
    found = services.summary(account)
    return _tile(
        "hostel",
        "Out on exeat",
        found["out"],
        f"{found['late']} late back" if found["late"] else f"{found['boarders']} boarders",
        tone="alert" if found["late"] else "ok",
        link="/hostel?tab=exeats&show=late" if found["late"] else "/hostel?tab=exeats",
    )


def _inventory(account):
    from apps.inventory import services

    if not services.manages(account):
        return None
    found = services.summary(account)
    return _tile(
        "inventory",
        "Low stock",
        found["low"],
        f"{_plural(found['waiting'], 'request')} waiting",
        tone="attention" if found["low"] or found["waiting"] else "ok",
        link="/inventory?tab=requests" if found["waiting"] else "/inventory?low=1",
    )


def _documents(account):
    from apps.documents import services

    if not services.manages(account):
        return None
    found = services.summary(account)
    return _tile(
        "documents",
        "Documents to review",
        found["waiting"],
        f"{found['expiring']} expiring in 30 days",
        tone="attention" if found["waiting"] or found["expired"] else "ok",
        link="/documents?tab=review" if found["waiting"] else "/documents?tab=expiring",
    )


def office(account, enabled, now: datetime) -> list[dict]:
    """The tiles for an admin's (or a module office's) dashboard, in the sidebar's order."""
    from .services import _can

    builders = (
        ("library", lambda: _library(account)),
        ("transport", lambda: _transport(account, now)),
        ("hostel", lambda: _hostel(account)),
        ("inventory", lambda: _inventory(account)),
        ("documents", lambda: _documents(account)),
        ("discipline", lambda: _discipline(account, now)),
        ("health", lambda: _health(account, now)),
    )
    tiles = []
    for module, build in builders:
        if not _can(account, module, "view", enabled):
            continue
        tile = build()
        if tile is not None:
            tiles.append(tile)
    return tiles


# --- a parent's child -------------------------------------------------------------------------


def _bus(student, now: datetime):
    from apps.transport.models import Boarding
    from apps.transport.services import open_riders

    ride = (
        open_riders(on=now.date()).filter(student=student).select_related("route", "stop").first()
    )
    if ride is None:
        return None
    marks = {
        m.register.trip: m.boarded
        for m in Boarding.objects.select_related("register").filter(
            student=student, register__date=now.date(), register__submitted_at__isnull=False
        )
    }
    trip = "afternoon" if now.hour >= 12 else "morning"
    boarded = marks.get(trip)
    if boarded is None:
        value, tone = "Not taken yet", "ok"
    elif boarded:
        value, tone = "On the bus" if trip == "afternoon" else "Boarded", "ok"
    else:
        value, tone = "Didn’t board", "attention"
    stop = f" · {ride.stop.name}" if ride.stop else ""
    return _tile(
        "transport",
        f"School bus ({trip})",
        value,
        f"{ride.route.name}{stop}",
        tone=tone,
        link="/transport",
    )


def _boarding(student, now: datetime):
    from apps.hostel.models import Exeat
    from apps.hostel.services import current_stays, when

    stay = current_stays([student.pk]).get(student.pk)
    if stay is None:
        return None
    exeat = (
        Exeat.objects.filter(student=student, cancelled_at__isnull=True, returned_at__isnull=True)
        .filter(Q(left_at__isnull=False) | Q(leaves_at__gte=now - timedelta(days=1)))
        .order_by("leaves_at")
        .first()
    )
    if exeat is not None and exeat.left_at:
        late = exeat.due_back_at < now
        value = "Late back" if late else "On exeat"
        detail = f"Due back {when(exeat.due_back_at)}"
        tone = "alert" if late else "ok"
    elif exeat is not None:
        value, detail, tone = "Exeat granted", f"Leaves {when(exeat.leaves_at)}", "ok"
    else:
        room = f" · {stay.room.name}" if stay.room else ""
        value, detail, tone = "In the hostel", f"{stay.hostel.name}{room}", "ok"
    return _tile("hostel", "Boarding", value, detail, tone=tone, link="/hostel")


def _books(student, now: datetime):
    from apps.library.models import Loan

    out = Loan.objects.filter(student=student, outcome=Loan.Outcome.OUT)
    count = out.count()
    if not count:
        return None
    overdue = out.filter(due_on__lt=now.date()).count()
    return _tile(
        "library",
        "Library books",
        count,
        f"{overdue} overdue" if overdue else "None overdue",
        tone="attention" if overdue else "ok",
        link="/library",
    )


def child(account, student, enabled, now: datetime) -> list[dict]:
    from .services import _can

    builders = (
        ("transport", _bus),
        ("hostel", _boarding),
        ("library", _books),
    )
    tiles = []
    for module, build in builders:
        if not _can(account, module, "view", enabled):
            continue
        tile = build(student, now)
        if tile is not None:
            tiles.append(tile)
    return tiles

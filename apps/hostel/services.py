"""Hostel: boarding houses and their rooms, boarders and beds, exeats, the nightly roll call,
and the boarding fee each boarder pays.

Who does what:
- The hostel office (whole-school staff whose role can edit the hostel: admins, the senior
  housemaster) keeps the hostels, rooms and boarders, and can do anything house staff do.
- A hostel's housemaster or housemistress and its other house staff see its boarders, grant
  exeats, mark boarders out and back, and take its roll call each night.
- Parents see their children's hostel, room and house staff, and their exeats; they're told
  when an exeat is granted, when their child leaves and when they're back, and if a return
  is late.
"""

from datetime import date, datetime, timedelta
from decimal import Decimal

from django.db.models import Count, Q
from django.utils import timezone

from apps.audit.services import record_event
from apps.campuses.services import limit_students
from apps.core.errors import ApiError, Conflict
from apps.people.models import Staff, Student
from apps.people.services.scope import students_for
from apps.tenancy.context import atomic

from .models import Boarder, Exeat, Hostel, RollCall, RollMark, Room

HOSTEL_FIELDS = ("name", "gender", "master", "fee", "notes", "active")
EDIT_WINDOW_DAYS = 7


def denied(message: str) -> ApiError:
    return ApiError(message, code="permission_denied", status=403)


def short(day: date) -> str:
    return f"{day.day} {day:%b}"


def when(moment: datetime) -> str:
    """ "Fri 5 Dec, 15:00" in the school's time."""
    local = timezone.localtime(moment)
    return f"{local:%a} {local.day} {local:%b}, {local:%H:%M}"


# --- who ----------------------------------------------------------------------------------------


def manages(account) -> bool:
    whole = account.role.data_scope == "all" or account.role.is_system
    return whole and "edit" in account.permission_map().get("hostel", [])


def staff_hostels(account):
    """Hostels this person is housemaster or house staff of."""
    return Hostel.objects.filter(Q(master__account=account) | Q(staff__account=account)).distinct()


def on_staff(account, hostel: Hostel) -> bool:
    return staff_hostels(account).filter(pk=hostel.pk).exists()


def runs(account, hostel: Hostel) -> bool:
    """May grant exeats, mark boarders out and back and take the roll call."""
    return manages(account) or on_staff(account, hostel)


def visible_hostels(account):
    """The office: every hostel. Families: their children's. House staff: theirs. Other
    whole-school staff (a head teacher looking): every hostel."""
    hostels = Hostel.objects.select_related("master")
    if manages(account):
        return hostels
    if account.role.data_scope in {"own_children", "self"}:
        return hostels.filter(boarders__student__in=students_for(account)).distinct()
    mine = staff_hostels(account)
    if mine.exists():
        return hostels.filter(pk__in=mine.values("pk"))
    if account.role.data_scope == "all" or account.role.is_system:
        return hostels
    return hostels.none()


def open_boarders(*, on: date | None = None):
    """Boarders with a bed on a day (today by default)."""
    on = on or timezone.localdate()
    return (
        Boarder.objects.filter(starts_on__lte=on)
        .filter(Q(ends_on__isnull=True) | Q(ends_on__gte=on))
        .filter(student__status=Student.Status.ACTIVE)
    )


def office_accounts():
    from apps.access.models import SchoolAccount

    accounts = SchoolAccount.objects.select_related("user", "role").filter(
        status=SchoolAccount.Status.ACTIVE
    )
    return [a for a in accounts if manages(a)]


def house_accounts(hostel: Hostel) -> list:
    people = [hostel.master, *hostel.staff.all()] if hostel.pk else []
    return [p.account for p in people if p is not None and p.account_id]


def _staff_and_office(hostel: Hostel) -> list:
    found = {a.pk: a for a in [*house_accounts(hostel), *office_accounts()]}
    return list(found.values())


# --- hostels and rooms --------------------------------------------------------------------------


def save_hostel(data: dict, *, hostel: Hostel | None = None, account, request=None) -> Hostel:
    if not manages(account):
        raise denied("The hostel office keeps the hostels.")
    name = data.get("name", hostel.name if hostel else "").strip()
    if not name:
        raise ApiError("Give the hostel a name.", code="invalid", extra={"name": ["Required."]})
    if data.get("fee") is not None and data["fee"] < 0:
        raise ApiError("A fee can’t be below zero.", code="invalid", extra={"fee": ["Check."]})
    gender = data.get("gender")
    if hostel is not None and gender and gender != hostel.gender and gender != "mixed":
        wrong = (
            open_boarders()
            .filter(hostel=hostel)
            .exclude(student__gender=gender)
            .select_related("student")
            .first()
        )
        if wrong is not None:
            raise Conflict(
                f"{wrong.student.full_name} boards here. Move them before changing who the "
                "hostel is for.",
                code="has_boarders",
            )
    with atomic():
        hostel = hostel or Hostel()
        for key in HOSTEL_FIELDS:
            if key in data:
                value = data[key]
                setattr(hostel, key, value.strip() if isinstance(value, str) else value)
        hostel.save()
        if "staff" in data:
            hostel.staff.set(data["staff"])
        if "rooms" in data:
            set_rooms(hostel, data["rooms"])
        record_event(
            "hostel.saved", actor=account.user, target=hostel, summary=hostel.name, request=request
        )
    return hostel


def set_rooms(hostel: Hostel, rooms: list[dict]) -> None:
    """Replace a hostel's rooms with this ordered list ({id?, name, beds}). Boarders in a room
    that's removed keep their hostel with no room."""
    keep = []
    existing = {str(r.public_id): r for r in hostel.rooms.all()}
    names = set()
    for position, item in enumerate(rooms):
        name = (item.get("name") or "").strip()
        if not name:
            raise ApiError(
                "Every room needs a name.", code="invalid", extra={"rooms": ["Name each room."]}
            )
        if name.lower() in names:
            raise ApiError(
                f"There are two rooms called {name}.",
                code="invalid",
                extra={"rooms": ["Give each room its own name."]},
            )
        names.add(name.lower())
        room = existing.get(str(item.get("id") or "")) or Room(hostel=hostel)
        room.name = name[:40]
        room.beds = max(1, min(int(item.get("beds") or 1), 200))
        room.position = position
        room.save()
        keep.append(room.pk)
    for room in hostel.rooms.exclude(pk__in=keep):
        Boarder.objects.filter(room=room).update(room=None, bed="")
        room.delete()


def delete_hostel(hostel: Hostel, *, account, request=None) -> None:
    if not manages(account):
        raise denied("The hostel office keeps the hostels.")
    if Boarder.objects.filter(hostel=hostel).exists():
        raise Conflict(
            "This hostel has boarders on record. Switch it off instead, so their history stays.",
            code="has_boarders",
        )
    with atomic():
        hostel.delete(by=account.user)
        record_event(
            "hostel.deleted",
            actor=account.user,
            target=hostel,
            summary=hostel.name,
            request=request,
        )


def beds_taken(rooms) -> dict:
    return {
        r["room"]: r["n"]
        for r in open_boarders().filter(room__in=rooms).values("room").annotate(n=Count("pk"))
    }


def boarder_counts(hostels) -> dict:
    return {
        r["hostel"]: r["n"]
        for r in open_boarders().filter(hostel__in=hostels).values("hostel").annotate(n=Count("pk"))
    }


def beds_in(hostels) -> dict:
    found: dict[int, int] = {}
    for room in Room.objects.filter(hostel__in=hostels):
        found[room.hostel_id] = found.get(room.hostel_id, 0) + room.beds
    return found


# --- boarders -----------------------------------------------------------------------------------


def _check_room(hostel: Hostel, room: Room | None) -> None:
    if room is not None and room.hostel_id != hostel.pk:
        raise ApiError(
            "That room isn’t in this hostel.",
            code="invalid",
            extra={"room": ["Choose a room in the hostel."]},
        )


def _check_fits(student: Student, hostel: Hostel) -> None:
    if hostel.gender != Hostel.Gender.MIXED and student.gender != hostel.gender:
        raise Conflict(
            f"{hostel.name} is a {hostel.get_gender_display().lower()}’ hostel.",
            code="wrong_hostel",
        )


def _room_full(room: Room | None, *, excluding: Boarder | None = None) -> bool:
    if room is None:
        return False
    sleeping = open_boarders().filter(room=room)
    if excluding is not None:
        sleeping = sleeping.exclude(pk=excluding.pk)
    return sleeping.count() >= room.beds


def _check_bed(room: Room | None, bed: str, *, excluding: Boarder | None = None) -> None:
    if room is None or not bed:
        return
    taken = open_boarders().filter(room=room, bed__iexact=bed).select_related("student")
    if excluding is not None:
        taken = taken.exclude(pk=excluding.pk)
    other = taken.first()
    if other is not None:
        raise Conflict(
            f"Bed {bed} in {room.name} is {other.student.full_name}’s.",
            code="bed_taken",
            extra={"bed": ["Taken."]},
        )


def add_boarder(account, student: Student, hostel: Hostel, data: dict, *, request=None) -> Boarder:
    if not manages(account):
        raise denied("The hostel office gives out beds.")
    if student.status != Student.Status.ACTIVE:
        raise Conflict(f"{student.full_name} isn’t at the school now.", code="not_active")
    if not hostel.active:
        raise Conflict("This hostel is switched off.", code="hostel_off")
    _check_fits(student, hostel)
    room = data.get("room")
    bed = (data.get("bed") or "").strip()
    _check_room(hostel, room)
    current = (
        Boarder.objects.filter(student=student, ends_on__isnull=True)
        .select_related("hostel")
        .first()
    )
    if current is not None:
        raise Conflict(
            f"{student.full_name} already boards in {current.hostel.name}. Move them instead.",
            code="already_boarding",
            extra={"boarder": str(current.public_id)},
        )
    if _room_full(room) and not data.get("over_capacity"):
        raise Conflict(
            f"{room.name} has {room.beds} beds, all taken. Add anyway?", code="room_full"
        )
    _check_bed(room, bed)
    with atomic():
        boarder = Boarder.objects.create(
            student=student,
            hostel=hostel,
            room=room,
            bed=bed,
            starts_on=data.get("starts_on") or timezone.localdate(),
        )
        record_event(
            "hostel.boarder_added",
            actor=account.user,
            target=boarder,
            summary=f"{student.full_name} · {hostel.name}",
            request=request,
        )
    return boarder


def change_boarder(account, boarder: Boarder, data: dict, *, request=None) -> Boarder:
    """Change the room or bed, or move to another hostel (the old stay ends last night and a
    new one starts today, so the history and the fees stay right)."""
    if not manages(account):
        raise denied("The hostel office moves boarders.")
    if boarder.ends_on is not None:
        raise Conflict("This stay has ended.", code="stay_ended")
    hostel = data.get("hostel") or boarder.hostel
    moving = hostel.pk != boarder.hostel_id
    room = data.get("room", None if moving else boarder.room)
    bed = (data.get("bed", "" if moving else boarder.bed) or "").strip()
    _check_room(hostel, room)
    if moving:
        if not hostel.active:
            raise Conflict("This hostel is switched off.", code="hostel_off")
        _check_fits(boarder.student, hostel)
    changing_room = moving or (room.pk if room else None) != boarder.room_id
    if changing_room and _room_full(room, excluding=boarder) and not data.get("over_capacity"):
        raise Conflict(
            f"{room.name} has {room.beds} beds, all taken. Move anyway?", code="room_full"
        )
    _check_bed(room, bed, excluding=boarder)
    today = timezone.localdate()
    with atomic():
        if moving and boarder.starts_on < today:
            boarder.ends_on = today - timedelta(days=1)
            boarder.save(update_fields=["ends_on", "updated_at"])
            boarder = Boarder.objects.create(
                student=boarder.student, hostel=hostel, room=room, bed=bed, starts_on=today
            )
        else:
            boarder.hostel, boarder.room, boarder.bed = hostel, room, bed
            boarder.save()
        record_event(
            "hostel.boarder_changed",
            actor=account.user,
            target=boarder,
            summary=f"{boarder.student.full_name} · {hostel.name}",
            request=request,
        )
    return boarder


def end_boarding(account, boarder: Boarder, *, on: date | None = None, request=None) -> Boarder:
    if not manages(account):
        raise denied("The hostel office ends a stay.")
    if boarder.ends_on is not None:
        raise Conflict("This stay has already ended.", code="stay_ended")
    with atomic():
        boarder.ends_on = max(on or timezone.localdate(), boarder.starts_on)
        boarder.save(update_fields=["ends_on", "updated_at"])
        record_event(
            "hostel.boarder_ended",
            actor=account.user,
            target=boarder,
            summary=f"{boarder.student.full_name} · {boarder.hostel.name}",
            request=request,
        )
    return boarder


def boarders_in_term(term, student_ids) -> dict:
    """student id → their hostel's fee (None: the fee structure's amount) for students
    boarding at any time in the term. Used by fees invoices; the latest stay wins."""
    found: dict[int, Decimal | None] = {}
    stays = (
        Boarder.objects.select_related("hostel")
        .filter(student_id__in=list(student_ids), starts_on__lte=term.ends_on)
        .filter(Q(ends_on__isnull=True) | Q(ends_on__gte=term.starts_on))
        .order_by("starts_on")
    )
    for stay in stays:
        found[stay.student_id] = stay.hostel.fee
    return found


def current_stays(student_ids) -> dict:
    """student id → their open Boarder row."""
    return {
        b.student_id: b
        for b in open_boarders()
        .filter(student_id__in=list(student_ids))
        .select_related("hostel", "room")
    }


# --- exeats -------------------------------------------------------------------------------------


def visible_exeats(account):
    exeats = Exeat.objects.select_related("student", "hostel")
    if manages(account):
        return limit_students(account, exeats, "student")  # Multi-Campus (G4)
    if account.role.data_scope in {"own_children", "self"}:
        return exeats.filter(student__in=students_for(account))
    return exeats.filter(hostel__in=visible_hostels(account))


def _stay(student: Student) -> Boarder:
    stay = open_boarders().filter(student=student).select_related("hostel").first()
    if stay is None:
        raise Conflict(f"{student.full_name} isn’t a boarder.", code="not_boarding")
    return stay


def grant_exeat(account, student: Student, data: dict, *, school=None, request=None) -> Exeat:
    stay = _stay(student)
    if not runs(account, stay.hostel):
        raise denied("The student’s house staff grant exeats.")
    leaves_at, due_back_at = data["leaves_at"], data["due_back_at"]
    if due_back_at <= leaves_at:
        raise ApiError(
            "They must be due back after they leave.",
            code="invalid",
            extra={"due_back_at": ["After leaving."]},
        )
    if leaves_at < timezone.now() - timedelta(days=1):
        raise ApiError(
            "An exeat can’t start in the past.", code="invalid", extra={"leaves_at": ["Check."]}
        )
    clash = (
        Exeat.objects.filter(student=student, cancelled_at__isnull=True, returned_at__isnull=True)
        .filter(leaves_at__lt=due_back_at, due_back_at__gt=leaves_at)
        .exists()
    )
    if clash:
        raise Conflict(f"{student.full_name} already has an exeat at that time.", code="has_exeat")
    with atomic():
        exeat = Exeat.objects.create(
            student=student,
            hostel=stay.hostel,
            kind=data.get("kind", Exeat.Kind.WEEKEND),
            reason=(data.get("reason") or "").strip(),
            collected_by=(data.get("collected_by") or "").strip(),
            leaves_at=leaves_at,
            due_back_at=due_back_at,
            granted_by=account.user,
        )
        record_event(
            "hostel.exeat_granted",
            actor=account.user,
            target=exeat,
            summary=f"{student.full_name} · {short(timezone.localtime(leaves_at).date())}",
            request=request,
        )
    _tell(school, exeat, "granted")
    return exeat


def change_exeat(account, exeat: Exeat, data: dict, *, request=None) -> Exeat:
    """Before they leave: the times, reason or who collects them. While out: the time due
    back (an extension)."""
    if not runs(account, exeat.hostel):
        raise denied("The student’s house staff change exeats.")
    if exeat.status in {"cancelled", "back"}:
        raise Conflict("This exeat is over.", code="exeat_over")
    if exeat.status == "out":
        data = {k: v for k, v in data.items() if k == "due_back_at"}
    for key in ("kind", "reason", "collected_by", "leaves_at", "due_back_at"):
        if key in data:
            value = data[key]
            setattr(exeat, key, value.strip() if isinstance(value, str) else value)
    if exeat.due_back_at <= exeat.leaves_at:
        raise ApiError(
            "They must be due back after they leave.",
            code="invalid",
            extra={"due_back_at": ["After leaving."]},
        )
    if "due_back_at" in data and exeat.due_back_at > timezone.now():
        exeat.late_told_at = None
    with atomic():
        exeat.save()
        record_event(
            "hostel.exeat_changed",
            actor=account.user,
            target=exeat,
            summary=exeat.student.full_name,
            request=request,
        )
    return exeat


def exeat_action(account, exeat: Exeat, action: str, *, school=None, request=None) -> Exeat:
    """left (they've gone), back (they've returned), cancel (before they go)."""
    if not runs(account, exeat.hostel):
        raise denied("The student’s house staff mark exeats.")
    now = timezone.now()
    status = exeat.status
    if action == "left":
        if status != "granted":
            raise Conflict("Only an exeat waiting to start can be marked as left.", code=status)
        exeat.left_at = now
    elif action == "back":
        if status != "out":
            raise Conflict("Only a student who has left can be marked back.", code=status)
        exeat.returned_at = now
    elif action == "cancel":
        if status != "granted":
            raise Conflict("Only an exeat that hasn’t started can be cancelled.", code=status)
        exeat.cancelled_at = now
    else:
        raise ApiError("Unknown action.", code="invalid")
    with atomic():
        exeat.save()
        record_event(
            f"hostel.exeat_{'cancelled' if action == 'cancel' else action}",
            actor=account.user,
            target=exeat,
            summary=exeat.student.full_name,
            request=request,
        )
    _tell(school, exeat, action)
    return exeat


def _tell(school, exeat: Exeat, what: str) -> None:
    from apps.communication.services import notify as notifier
    from apps.notifications.events import HOSTEL_EXEAT

    if school is None or what == "cancel":
        return
    student = exeat.student
    first = student.first_name
    sms = None
    if what == "granted":
        title = f"Exeat for {first}"
        body = (
            f"{exeat.hostel.name}: may leave {when(exeat.leaves_at)}, "
            f"back by {when(exeat.due_back_at)}."
        )
        if exeat.collected_by:
            body += f" Collected by {exeat.collected_by}."
    elif what == "left":
        title = f"{first} has left school on exeat"
        body = f"Due back at {exeat.hostel.name} by {when(exeat.due_back_at)}."
        sms = (
            f"{school.name}: {first} {student.last_name} left school on exeat at "
            f"{timezone.localtime(exeat.left_at):%H:%M}, due back {when(exeat.due_back_at)}."
        )
    elif what == "back":
        title = f"{first} is back at school"
        body = f"Back at {exeat.hostel.name}, {when(exeat.returned_at)}."
        sms = f"{school.name}: {first} {student.last_name} is back in the hostel."
    else:  # late
        title = f"{first} hasn’t returned from exeat"
        body = (
            f"{first} was due back at {exeat.hostel.name} by {when(exeat.due_back_at)}. "
            "Please call the school."
        )
        sms = (
            f"{school.name}: {first} {student.last_name} was due back from exeat by "
            f"{when(exeat.due_back_at)} and hasn't returned. Please call the school."
        )
    notifier.tell_family(
        school,
        HOSTEL_EXEAT,
        student,
        title=title,
        body=body,
        link="/hostel",
        dedupe=f"exeat:{exeat.pk}:{what}:{exeat.due_back_at:%Y%m%d%H%M}",
        sms_text=sms,
        purpose="hostel.exeat",
    )


def flag_late(school) -> int:
    """Exeats past their time with the student still out: the family, the house staff and
    the office are told once (again if the time is extended and missed)."""
    from apps.communication.services import notify as notifier
    from apps.notifications.events import HOSTEL_LATE

    late = Exeat.objects.select_related("student", "hostel", "hostel__master").filter(
        left_at__isnull=False,
        returned_at__isnull=True,
        cancelled_at__isnull=True,
        late_told_at__isnull=True,
        due_back_at__lt=timezone.now(),
    )
    told = 0
    for exeat in late:
        _tell(school, exeat, "late")
        notifier.notify(
            school,
            HOSTEL_LATE,
            accounts=_staff_and_office(exeat.hostel),
            title=f"Late from exeat · {exeat.student.full_name}",
            body=f"{exeat.hostel.name}: due back by {when(exeat.due_back_at)}.",
            link=f"/hostel?tab=exeats&show=late&hostel={exeat.hostel.public_id}",
            action_label="Open",
            dedupe=f"exeat_late:{exeat.pk}:{exeat.due_back_at:%Y%m%d%H%M}",
        )
        Exeat.objects.filter(pk=exeat.pk).update(late_told_at=timezone.now())
        told += 1
    return told


def out_tonight(hostel: Hostel, day: date) -> set[int]:
    """Students of this hostel away on exeat on the night of `day`: they left by the end of
    that day and weren't back by 9 pm."""
    start = timezone.make_aware(datetime.combine(day, datetime.min.time()))
    night, end = start + timedelta(hours=21), start + timedelta(days=1)
    return set(
        Exeat.objects.filter(
            hostel=hostel,
            cancelled_at__isnull=True,
            left_at__isnull=False,
            left_at__lt=end,
        )
        .filter(Q(returned_at__isnull=True) | Q(returned_at__gt=night))
        .values_list("student_id", flat=True)
    )


# --- the roll call ------------------------------------------------------------------------------


def _expected(hostel: Hostel, day: date):
    return (
        open_boarders(on=day)
        .filter(hostel=hostel)
        .select_related("student", "room")
        .order_by("room__position", "room__name", "bed", "student__last_name")
    )


def _check_roll(account, hostel: Hostel, day: date) -> None:
    if not runs(account, hostel):
        raise denied("The hostel’s house staff take its roll call.")
    today = timezone.localdate()
    if day > today:
        raise ApiError("A roll call can’t be for a night still to come.", code="invalid")
    if day < today - timedelta(days=EDIT_WINDOW_DAYS) and not manages(account):
        raise Conflict(
            "Roll calls older than a week can only be changed by the office.", code="too_old"
        )


def roll_call(account, hostel: Hostel, day: date) -> dict:
    """The boarders expected that night, with their marks if it's been taken (and who is out
    on exeat, suggested as such)."""
    _check_roll(account, hostel, day)
    found = RollCall.objects.filter(hostel=hostel, date=day).first()
    marks = {m.student_id: m.status for m in found.marks.all()} if found else {}
    return {
        "roll_call": found,
        "boarders": list(_expected(hostel, day)),
        "marks": marks,
        "away": out_tonight(hostel, day),
    }


def save_roll_call(
    account, hostel: Hostel, day: date, marks: dict, *, submit: bool, school=None
) -> RollCall:
    """`marks`: student pk → status. Submitting tells the house staff and the office about
    anyone absent (once)."""
    _check_roll(account, hostel, day)
    boarders = {b.student_id: b for b in _expected(hostel, day)}
    if set(marks) - set(boarders):
        raise ApiError("Some of these students don’t board here.", code="invalid")
    if submit and set(boarders) - set(marks):
        raise ApiError("Mark every boarder before you submit.", code="incomplete")
    with atomic():
        sheet, _ = RollCall.objects.get_or_create(
            hostel=hostel, date=day, defaults={"taken_by": account.user}
        )
        for student_id, status in marks.items():
            RollMark.objects.update_or_create(
                roll_call=sheet, student_id=student_id, defaults={"status": status}
            )
        first_submit = submit and sheet.submitted_at is None
        if first_submit:
            sheet.submitted_at = timezone.now()
            sheet.taken_by = account.user
            sheet.save(update_fields=["submitted_at", "taken_by", "updated_at"])
        record_event(
            "hostel.roll_call_saved",
            actor=account.user,
            target=sheet,
            summary=f"{hostel.name} · {short(day)}",
        )
    if first_submit:
        _tell_absent(school, sheet, boarders)
    return sheet


def _tell_absent(school, sheet: RollCall, boarders: dict) -> None:
    from apps.communication.services import notify as notifier
    from apps.notifications.events import HOSTEL_ROLL_ABSENT

    if school is None:
        return
    absent = [
        boarders[m.student_id].student
        for m in sheet.marks.filter(status=RollMark.Status.ABSENT)
        if m.student_id in boarders
    ]
    if not absent:
        return
    names = ", ".join(s.full_name for s in absent[:8])
    if len(absent) > 8:
        names += f" and {len(absent) - 8} more"
    hostel = sheet.hostel
    notifier.notify(
        school,
        HOSTEL_ROLL_ABSENT,
        accounts=_staff_and_office(hostel),
        title=f"{len(absent)} absent at roll call · {hostel.name}",
        body=f"{short(sheet.date)}: {names}. Not on exeat.",
        link=f"/hostel/{hostel.public_id}/roll-call?date={sheet.date.isoformat()}",
        action_label="Open",
        dedupe=f"roll_absent:{sheet.pk}",
    )


# --- figures ------------------------------------------------------------------------------------


def summary(account=None) -> dict:
    """Hostels are the school's; boarders and exeats the campuses in force (G4)."""
    hostels = Hostel.objects.filter(active=True)
    now = timezone.now()
    out = Exeat.objects.filter(
        left_at__isnull=False, returned_at__isnull=True, cancelled_at__isnull=True
    )
    boarders = open_boarders()
    if account is not None:
        out = limit_students(account, out, "student")
        boarders = limit_students(account, boarders, "student")
    return {
        "hostels": hostels.count(),
        "beds": sum(beds_in(hostels).values()),
        "boarders": boarders.count(),
        "out": out.count(),
        "late": out.filter(due_back_at__lt=now).count(),
    }


def house_staff():
    """Who can be a housemaster or house staff: active staff."""
    return Staff.objects.filter(status=Staff.Status.ACTIVE).order_by("last_name", "first_name")

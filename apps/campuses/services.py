from contextvars import ContextVar

from django.db.models import Q

from apps.audit.services import record_event
from apps.core.errors import ApiError, Conflict
from apps.tenancy.context import atomic, current_modules

from .models import Campus

MODULE = "multi-campus"
COOKIE = "campus"

_chosen: ContextVar[str] = ContextVar("chosen_campus", default="")


def choose(public_id: str):
    return _chosen.set(public_id or "")


def reset(token) -> None:
    _chosen.reset(token)


def on() -> bool:
    modules = current_modules()
    return modules is None or MODULE in modules


def allowed(account) -> list[int] | None:
    if not on() or account is None or account.role.is_system:
        return None
    ids = list(account.campuses.values_list("pk", flat=True))
    return ids or None


def limits(account) -> list[int] | None:
    if not on():
        return None
    mine = allowed(account)
    chosen = _chosen.get()
    if chosen:
        found = Campus.objects.filter(public_id=chosen).values_list("pk", flat=True).first()
        if found is not None and (mine is None or found in mine):
            return [found]
    return mine


def choices(account) -> list[dict]:
    if not on():
        return []
    mine = allowed(account)
    found = (
        Campus.objects.filter(active=True) if mine is None else Campus.objects.filter(pk__in=mine)
    )
    return [{"id": str(c.public_id), "name": c.name, "code": c.code} for c in found]


def chosen_campus(account) -> Campus | None:
    ids = limits(account)
    if ids and len(ids) == 1 and _chosen.get():
        return Campus.objects.filter(pk=ids[0]).first()
    return None


def class_ids(ids: list[int]) -> list[int]:
    from apps.academics.models import SchoolClass

    return list(SchoolClass.objects.filter(campus_id__in=ids).values_list("pk", flat=True))


def students_in(ids: list[int]):
    from apps.academics.services.years import current_year
    from apps.people.models import Enrollment, Student

    classes = class_ids(ids)
    year = current_year()
    if year is None:
        return Student.objects.filter(enrollments__school_class_id__in=classes).distinct()
    now = Q(enrollments__year=year, enrollments__school_class_id__in=classes)
    this_year = Enrollment.objects.filter(year=year).values("student_id")
    earlier = Q(enrollments__school_class_id__in=classes) & ~Q(pk__in=this_year)
    return Student.objects.filter(now | earlier).distinct()


def limit_students(account, queryset, field: str = ""):
    ids = limits(account)
    if ids is None:
        return queryset
    key = f"{field}__in" if field else "pk__in"
    return queryset.filter(**{key: students_in(ids).values("pk")})


def limit_classes(account, queryset, field: str = ""):
    ids = limits(account)
    if ids is None:
        return queryset
    key = f"{field}__campus_id__in" if field else "campus_id__in"
    return queryset.filter(**{key: ids})


def limit_staff(account, queryset):
    ids = limits(account)
    if ids is None:
        return queryset
    return queryset.filter(
        Q(account__isnull=True) | Q(account__campuses__isnull=True) | Q(account__campuses__in=ids)
    ).distinct()


def limit_people(
    account, queryset, *, student: str | None = "student", staff: str | None = "staff"
):
    from apps.people.models import Staff

    ids = limits(account)
    if ids is None:
        return queryset
    keep = Q()
    nobody = Q()
    if student:
        keep |= Q(**{f"{student}__in": students_in(ids).values("pk")})
        nobody &= Q(**{f"{student}__isnull": True})
    if staff:
        keep |= Q(**{f"{staff}__in": limit_staff(account, Staff.objects.all()).values("pk")})
        nobody &= Q(**{f"{staff}__isnull": True})
    return queryset.filter(keep | nobody)


def limit_by_campus_field(account, queryset, field: str = "campus"):
    ids = limits(account)
    if ids is None:
        return queryset
    return queryset.filter(Q(**{f"{field}__isnull": True}) | Q(**{f"{field}_id__in": ids}))


def check_campus(account, campus: Campus | None, *, field: str = "campus") -> Campus | None:
    mine = allowed(account)
    if mine is None:
        return campus
    if campus is None:
        if len(mine) == 1:
            return Campus.objects.get(pk=mine[0])
        raise ApiError("Choose one of your campuses.", code="invalid", extra={field: ["Choose."]})
    if campus.pk not in mine:
        raise ApiError("That campus isn’t one of yours.", code="permission_denied", status=403)
    return campus


FIELDS = ("name", "code", "address", "phone", "head", "position", "active")


def save(account, data: dict, *, campus: Campus | None = None, request=None) -> Campus:
    name = (data.get("name", campus.name if campus else "") or "").strip()
    if not name:
        raise ApiError("Give the campus a name.", code="invalid", extra={"name": ["Required."]})
    clash = Campus.objects.filter(name__iexact=name)
    if campus is not None:
        clash = clash.exclude(pk=campus.pk)
    if clash.exists():
        raise Conflict(f"There’s already a campus called {name}.", code="campus_exists")
    with atomic():
        new = campus is None
        campus = campus or Campus(position=Campus.objects.count())
        for key in FIELDS:
            if key in data:
                value = data[key]
                setattr(campus, key, value.strip() if isinstance(value, str) else value)
        campus.name = name
        campus.code = campus.code.upper()
        campus.save()
        if new and Campus.objects.count() == 1:
            from apps.academics.models import SchoolClass

            SchoolClass.objects.filter(campus__isnull=True).update(campus=campus)
        record_event(
            "campuses.saved", actor=account.user, target=campus, summary=name, request=request
        )
    return campus


def delete(account, campus: Campus, *, request=None) -> None:
    from apps.academics.models import SchoolClass

    if SchoolClass.objects.filter(campus=campus).exists():
        raise Conflict("Move its classes to another campus first.", code="has_classes")
    with atomic():
        campus.accounts.clear()
        campus.delete(by=account.user)
        record_event(
            "campuses.deleted",
            actor=account.user,
            target=campus,
            summary=campus.name,
            request=request,
        )


def move_classes(account, campus: Campus, classes, *, request=None) -> int:
    from apps.academics.models import SchoolClass

    pks = [c.pk for c in classes]
    with atomic():
        moved = SchoolClass.objects.filter(pk__in=pks).exclude(campus=campus).update(campus=campus)
        record_event(
            "campuses.classes_moved",
            actor=account.user,
            target=campus,
            summary=f"{moved} classes to {campus.name}",
            request=request,
        )
    return moved


def set_access(account, person, campuses, *, request=None) -> None:
    if person.role.is_system and campuses:
        raise Conflict("The Super Admin always sees every campus.", code="system_role")
    if person.pk == account.pk and campuses:
        raise Conflict(
            "You can’t limit your own access. Ask another School Admin.", code="own_access"
        )
    with atomic():
        person.campuses.set(campuses)
        names = ", ".join(c.name for c in campuses) or "the whole school"
        record_event(
            "campuses.access_changed",
            actor=account.user,
            target=person,
            summary=f"{person.user.full_name} · {names}",
            request=request,
        )

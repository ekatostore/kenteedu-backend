"""Grade levels, classes and departments (wizard step 4, Classes & sections, Academic setup →
Departments)."""

from django.db.models import Count, Prefetch, Q, Sum

from apps.access.models import SchoolAccount
from apps.audit.services import record_event
from apps.core.errors import ApiError, Conflict
from apps.tenancy.context import atomic

from .. import templates
from ..models import Department, GradeLevel, GradingScale, SchoolClass


def levels_with_classes():
    return GradeLevel.objects.prefetch_related(
        Prefetch(
            "classes",
            queryset=SchoolClass.objects.select_related("class_teacher__user").order_by("section"),
        )
    ).select_related("grading_scale")


def summary(class_ids: list[int] | None = None) -> dict:
    """ "10 grade levels · 24 classes · room for 820 students". With class_ids (a teacher's
    own classes), the figures count only those classes and their levels."""
    classes = SchoolClass.objects.filter(level__deleted_at__isnull=True)
    if class_ids is not None:
        classes = classes.filter(pk__in=class_ids)
    totals = classes.aggregate(count=Count("id"), capacity=Sum("capacity"))
    levels = (
        GradeLevel.objects.count()
        if class_ids is None
        else classes.values("level_id").distinct().count()
    )
    departments = Department.objects.count()
    return {
        "grade_levels": levels,
        "classes": totals["count"] or 0,
        "capacity": totals["capacity"] or 0,
        "departments": departments,
        "sentence": f"{levels} grade level{'s' if levels != 1 else ''} · "
        f"{totals['count'] or 0} class{'es' if (totals['count'] or 0) != 1 else ''} · "
        f"room for {totals['capacity'] or 0:,} students",
    }


# --- templates ------------------------------------------------------------------------------


def apply_template(key: str, *, by=None, request=None) -> None:
    """Replace the grade levels and classes with a template's. Only before launch: later,
    classes hold students, so they're changed one by one."""
    template = templates.CLASS_TEMPLATES.get(key)
    if template is None:
        raise ApiError("That template doesn’t exist.", code="invalid_template")
    _refuse_if_students(SchoolClass.objects.all(), "The school")
    with atomic():
        for level in GradeLevel.objects.all():
            level.classes.all().delete()
            level.delete(by=by)
        for position, item in enumerate(template["levels"]):
            level = _revive_or_create_level(
                item.name,
                stage=item.stage,
                group=item.group,
                position=position,
                default_capacity=item.capacity,
            )
            for section in item.sections:
                _revive_or_create_class(level, section, capacity=item.capacity)
        # Levels pick up the scales already chosen for their stage (GES for Primary and JHS...).
        from .grading import apply_to_groups

        for scale in GradingScale.objects.exclude(template=""):
            groups = templates.GRADING_TEMPLATES.get(scale.template, {}).get("groups", ())
            apply_to_groups(scale, groups)
        record_event(
            "academics.structure_template",
            actor=by,
            summary=f"Started from “{template['label']}”",
            request=request,
        )


def _revive_or_create_level(name: str, **values) -> GradeLevel:
    level = GradeLevel.all_objects.filter(name=name, deleted_at__isnull=False).first()
    if level is None:
        return GradeLevel.objects.create(name=name, **values)
    for field, value in values.items():
        setattr(level, field, value)
    level.deleted_at = None
    level.deleted_by = None
    level.save()
    return level


def _revive_or_create_class(level: GradeLevel, section: str, **values) -> SchoolClass:
    found = SchoolClass.all_objects.filter(level=level, section=section).first()
    if found is None:
        return SchoolClass.objects.create(level=level, section=section, **values)
    for field, value in values.items():
        setattr(found, field, value)
    found.deleted_at = None
    found.deleted_by = None
    found.save()
    return found


# --- grade levels ---------------------------------------------------------------------------


def _unique_level_name(name: str, *, exclude: int | None = None) -> str:
    name = " ".join(name.split())
    clash = GradeLevel.objects.filter(name__iexact=name)
    if exclude:
        clash = clash.exclude(pk=exclude)
    if clash.exists():
        raise Conflict(
            "There’s already a grade level with that name.",
            code="level_exists",
            extra={"name": ["There’s already a grade level with that name."]},
        )
    return name


def create_level(data: dict, *, by=None, request=None) -> GradeLevel:
    with atomic():
        name = _unique_level_name(data["name"])
        position = data.get("position")
        if position is None:
            last = GradeLevel.objects.order_by("-position").first()
            position = (last.position + 1) if last else 0
        level = _revive_or_create_level(
            name,
            stage=data.get("stage", ""),
            group=data.get("group", "other"),
            position=position,
            default_capacity=data.get("default_capacity", 35),
        )
        for section in data.get("sections", []):
            _revive_or_create_class(level, section, capacity=level.default_capacity)
        record_event(
            "academics.level_created", actor=by, target=level, summary=level.name, request=request
        )
    return level


def update_level(level: GradeLevel, data: dict, *, by=None, request=None) -> GradeLevel:
    with atomic():
        if "name" in data:
            level.name = _unique_level_name(data["name"], exclude=level.pk)
        for field in ("stage", "group", "default_capacity", "grading_scale"):
            if field in data:
                setattr(level, field, data[field])
        level.save()
        if data.get("apply_capacity_to_classes") and "default_capacity" in data:
            level.classes.update(capacity=level.default_capacity)
        record_event(
            "academics.level_updated", actor=by, target=level, summary=level.name, request=request
        )
    return level


def reorder_levels(ordered_ids: list, *, by=None, request=None) -> None:
    """Drag to reorder: the ids in their new order (every live level, once)."""
    levels = {str(lvl.public_id): lvl for lvl in GradeLevel.objects.all()}
    wanted = [str(i) for i in ordered_ids]
    if sorted(wanted) != sorted(levels):
        raise ApiError("Send every grade level once, in the new order.", code="invalid_order")
    with atomic():
        for position, public_id in enumerate(wanted):
            GradeLevel.objects.filter(pk=levels[public_id].pk).update(position=position)
        record_event(
            "academics.levels_reordered",
            actor=by,
            summary=" → ".join(levels[i].name for i in wanted)[:200],
            request=request,
        )


def _refuse_if_students(classes, what: str) -> None:
    from apps.people.models import Enrollment

    count = Enrollment.objects.filter(
        school_class__in=classes, left_on__isnull=True, student__status__in=("active", "pending")
    ).count()
    if count:
        raise Conflict(
            f"{what} has {count} student{'s' if count != 1 else ''}. Move them to another "
            "class first.",
            code="has_students",
            extra={"students": count},
        )


def delete_level(level: GradeLevel, *, by=None, request=None) -> None:
    _refuse_if_students(level.classes.all(), level.name)
    with atomic():
        for school_class in level.classes.all():
            school_class.delete(by=by)
        level.delete(by=by)
        record_event(
            "academics.level_deleted", actor=by, target=level, summary=level.name, request=request
        )


# --- classes --------------------------------------------------------------------------------


def _teacher(account: SchoolAccount | None) -> SchoolAccount | None:
    if account is not None and account.role.kind != "staff":
        raise ApiError(
            "A class teacher must be a staff member.",
            code="invalid_teacher",
            extra={"class_teacher": ["Choose a staff member."]},
        )
    return account


def create_class(data: dict, *, by=None, request=None) -> SchoolClass:
    level = data["level"]
    section = data["section"].strip()
    with atomic():
        if SchoolClass.objects.filter(level=level, section__iexact=section).exists():
            raise Conflict(
                f"{level.name} already has a section {section}.",
                code="class_exists",
                extra={"section": ["That section exists."]},
            )
        school_class = _revive_or_create_class(
            level,
            section,
            room=data.get("room", ""),
            capacity=data.get("capacity") or level.default_capacity,
            class_teacher=_teacher(data.get("class_teacher")),
        )
        if "campus" in data:
            school_class.campus = data["campus"]
            school_class.save(update_fields=["campus", "updated_at"])
        from . import subjects as subject_service

        subject_service.sync_new_class(school_class)
        if data.get("copy_from") is not None:  # "Copy subjects and teachers from JHS 1A"
            subject_service.copy_teachers(data["copy_from"], school_class)
        record_event(
            "academics.class_created",
            actor=by,
            target=school_class,
            summary=school_class.name,
            request=request,
        )
    return school_class


def update_class(school_class: SchoolClass, data: dict, *, by=None, request=None):
    with atomic():
        if "section" in data and data["section"].strip() != school_class.section:
            section = data["section"].strip()
            if (
                SchoolClass.objects.filter(level=school_class.level, section__iexact=section)
                .exclude(pk=school_class.pk)
                .exists()
            ):
                raise Conflict(
                    "That section already exists.",
                    code="class_exists",
                    extra={"section": ["That section exists."]},
                )
            school_class.section = section
        for field in ("room", "capacity", "campus"):
            if field in data:
                setattr(school_class, field, data[field])
        if "class_teacher" in data:
            school_class.class_teacher = _teacher(data["class_teacher"])
        school_class.save()
        record_event(
            "academics.class_updated",
            actor=by,
            target=school_class,
            summary=school_class.name,
            request=request,
        )
    return school_class


def delete_class(school_class: SchoolClass, *, by=None, request=None) -> None:
    _refuse_if_students([school_class], school_class.name)
    with atomic():
        school_class.delete(by=by)
        record_event(
            "academics.class_deleted",
            actor=by,
            target=school_class,
            summary=school_class.name,
            request=request,
        )


def search_classes(params):
    queryset = SchoolClass.objects.select_related("level", "class_teacher__user", "campus").filter(
        level__deleted_at__isnull=True
    )
    if params.get("campus"):
        queryset = queryset.filter(campus__public_id=params["campus"])
    if params.get("group") in templates.STAGE_GROUPS:
        queryset = queryset.filter(level__group=params["group"])
    text = (params.get("q") or "").strip()
    if text:
        condition = (
            Q(level__name__icontains=text)
            | Q(section__iexact=text)
            | Q(room__icontains=text)
            | Q(class_teacher__user__full_name__icontains=text)
        )
        if len(text) > 1:  # "JHS 1A" → level "JHS 1", section "A"
            condition |= Q(level__name__iexact=text[:-1].strip(), section__iexact=text[-1])
        queryset = queryset.filter(condition)
    return queryset.order_by("level__position", "section")


# --- departments ----------------------------------------------------------------------------


def save_departments(names: list[str], *, by=None, request=None) -> None:
    """Wizard step 4: the department chips, as a whole list."""
    wanted = []
    for name in names:
        clean = " ".join(name.split())
        if clean and clean.lower() not in {w.lower() for w in wanted}:
            wanted.append(clean)
    with atomic():
        existing = {d.name.lower(): d for d in Department.objects.all()}
        for position, name in enumerate(wanted):
            department = existing.pop(name.lower(), None)
            if department is None:
                department = Department.all_objects.filter(name__iexact=name).first()
                if department is not None:
                    department.deleted_at = None
                    department.deleted_by = None
                else:
                    department = Department(name=name)
            department.position = position
            department.save()
        for department in existing.values():
            department.delete(by=by)
        record_event(
            "academics.departments_saved",
            actor=by,
            summary=", ".join(wanted)[:200] or "No departments",
            request=request,
        )


def create_department(data: dict, *, by=None, request=None) -> Department:
    name = " ".join(data["name"].split())
    with atomic():
        if Department.objects.filter(name__iexact=name).exists():
            raise Conflict(
                "There’s already a department with that name.",
                code="department_exists",
                extra={"name": ["There’s already a department with that name."]},
            )
        last = Department.objects.order_by("-position").first()
        department = Department.all_objects.filter(name__iexact=name).first() or Department(
            name=name
        )
        department.deleted_at = None
        department.deleted_by = None
        department.position = (last.position + 1) if last else 0
        department.head = _teacher(data.get("head"))
        department.save()
        record_event(
            "academics.department_created",
            actor=by,
            target=department,
            summary=department.name,
            request=request,
        )
    return department


def update_department(department: Department, data: dict, *, by=None, request=None):
    with atomic():
        if "name" in data:
            name = " ".join(data["name"].split())
            if Department.objects.filter(name__iexact=name).exclude(pk=department.pk).exists():
                raise Conflict(
                    "There’s already a department with that name.", code="department_exists"
                )
            department.name = name
        if "head" in data:
            department.head = _teacher(data["head"])
        department.save()
        record_event(
            "academics.department_updated",
            actor=by,
            target=department,
            summary=department.name,
            request=request,
        )
    return department


def delete_department(department: Department, *, by=None, request=None) -> None:
    with atomic():
        department.delete(by=by)
        record_event(
            "academics.department_deleted",
            actor=by,
            target=department,
            summary=department.name,
            request=request,
        )

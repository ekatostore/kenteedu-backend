from django.db.models import Q

from ..models import Guardian, Student


def _campus_ids(account):
    from apps.campuses.services import limits

    return limits(account)


def _campus(account, queryset):
    from apps.campuses.services import limit_students

    return limit_students(account, queryset)


def class_ids_for(account) -> list[int]:
    from apps.academics.models import ClassSubject, SchoolClass

    taught = ClassSubject.objects.filter(teacher__account=account).values_list(
        "school_class_id", flat=True
    )
    led = SchoolClass.objects.filter(class_teacher=account).values_list("id", flat=True)
    return list({*taught, *led})


def led_class_ids(account) -> list[int]:
    from apps.academics.models import SchoolClass

    return list(SchoolClass.objects.filter(class_teacher=account).values_list("id", flat=True))


def leads_class(account, school_class) -> bool:
    return account.role.data_scope == "all" or school_class.class_teacher_id == account.pk


def students_led_by(account):
    from apps.academics.services.years import current_year

    if account.role.data_scope == "all":
        return _campus(account, Student.objects.all())
    if account.role.data_scope != "own_classes":
        return Student.objects.none()
    year = current_year()
    if year is None:
        return Student.objects.none()
    return Student.objects.filter(
        enrollments__year=year, enrollments__school_class_id__in=led_class_ids(account)
    ).distinct()


def leads_student(account, student) -> bool:
    scope = account.role.data_scope
    if scope in {"all", "own_children", "self"}:
        return students_for(account).filter(pk=student.pk).exists()
    return students_led_by(account).filter(pk=student.pk).exists()


def students_for(account):
    from apps.academics.services.years import current_year

    queryset = Student.objects.all()
    scope = account.role.data_scope
    if scope == "all":
        return _campus(account, queryset)
    if scope == "own_classes":
        year = current_year()
        if year is None:
            return queryset.none()
        return queryset.filter(
            enrollments__year=year, enrollments__school_class_id__in=class_ids_for(account)
        ).distinct()
    if scope == "own_children":
        return queryset.filter(guardian_links__guardian__account=account).distinct()
    if scope == "self":
        return queryset.filter(account=account)
    return queryset.none()


def guardians_for(account):
    queryset = Guardian.objects.all()
    scope = account.role.data_scope
    if scope == "all" and _campus_ids(account) is None:
        return queryset
    if scope == "own_children":
        return queryset.filter(Q(account=account)).distinct()
    visible = students_for(account).values_list("id", flat=True)
    return queryset.filter(child_links__student_id__in=visible).distinct()

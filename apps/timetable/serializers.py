from rest_framework import serializers

from . import rules
from .models import Lesson, Period, SchoolDay, Timetable


class PeriodSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="public_id", read_only=True)
    starts_at = serializers.TimeField(format="%H:%M")
    ends_at = serializers.TimeField(format="%H:%M")

    class Meta:
        model = Period
        fields = ["id", "starts_at", "ends_at", "kind", "label"]


def school_day_data(day: SchoolDay, periods: list[Period]) -> dict:
    return {
        "days": [{"day": d, "name": rules.DAY_NAMES[d]} for d in day.days],
        "periods": PeriodSerializer(periods, many=True).data,
        "kinds": [{"key": k, "label": v} for k, v in rules.PERIOD_KINDS.items()],
    }


class PeriodInputSerializer(serializers.Serializer):
    id = serializers.UUIDField(required=False, allow_null=True)
    starts_at = serializers.TimeField(input_formats=["%H:%M", "%H:%M:%S"])
    ends_at = serializers.TimeField(input_formats=["%H:%M", "%H:%M:%S"])
    kind = serializers.ChoiceField(list(rules.PERIOD_KINDS), default=rules.LESSON)
    label = serializers.CharField(max_length=30, required=False, allow_blank=True)


class SchoolDayInputSerializer(serializers.Serializer):
    days = serializers.ListField(
        child=serializers.IntegerField(min_value=0, max_value=6), allow_empty=False, max_length=7
    )
    periods = PeriodInputSerializer(many=True, allow_empty=False, max_length=20)
    confirm = serializers.BooleanField(
        default=False, help_text="Remove lessons in removed periods or days."
    )


def lesson_data(lesson: Lesson, *, with_class: bool = False) -> dict:
    assignment = lesson.assignment
    teacher = assignment.teacher
    data = {
        "id": lesson.pk,
        "day": lesson.day,
        "period": str(lesson.period.public_id),
        "starts_at": lesson.period.starts_at.strftime("%H:%M"),
        "ends_at": lesson.period.ends_at.strftime("%H:%M"),
        "assignment": assignment.pk,
        "subject": {
            "id": str(assignment.subject.public_id),
            "name": assignment.subject.name,
            "code": assignment.subject.code,
        },
        "teacher": {
            "id": str(teacher.public_id),
            "full_name": teacher.full_name,
            "last_name": teacher.last_name,
            "status": teacher.status,
        }
        if teacher
        else None,
        "room": lesson.room,
    }
    if with_class:
        school_class = lesson.timetable.school_class
        data["school_class"] = {"id": str(school_class.public_id), "name": school_class.name}
        data["room"] = lesson.room or school_class.room
    return data


def timetable_data(timetable: Timetable | None) -> dict | None:
    if timetable is None:
        return None
    return {
        "id": str(timetable.public_id),
        "version": timetable.version,
        "status": timetable.status,
        "status_label": timetable.get_status_display(),
        "updated_at": timetable.updated_at,
        "published_at": timetable.published_at,
    }


class LessonInputSerializer(serializers.Serializer):
    day = serializers.IntegerField(min_value=0, max_value=6)
    period = serializers.SlugRelatedField(slug_field="public_id", queryset=Period.objects.all())
    assignment = serializers.IntegerField()
    room = serializers.CharField(max_length=40, required=False, allow_blank=True, default="")


class LessonMoveSerializer(serializers.Serializer):
    day = serializers.IntegerField(min_value=0, max_value=6)
    period = serializers.SlugRelatedField(slug_field="public_id", queryset=Period.objects.all())
    room = serializers.CharField(max_length=40, required=False, allow_blank=True)

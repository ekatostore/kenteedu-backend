from rest_framework import serializers

from apps.academics.models import SchoolClass
from apps.exams.serializers import PublicId

from .models import Campus


class CampusSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=80, required=False)
    code = serializers.CharField(max_length=10, required=False, allow_blank=True)
    address = serializers.CharField(max_length=200, required=False, allow_blank=True)
    phone = serializers.CharField(max_length=20, required=False, allow_blank=True)
    head = serializers.CharField(max_length=100, required=False, allow_blank=True)
    position = serializers.IntegerField(min_value=0, max_value=1000, required=False)
    active = serializers.BooleanField(required=False)


class MoveClassesSerializer(serializers.Serializer):
    classes = PublicId(SchoolClass.objects.all(), many=True)


class AccessSerializer(serializers.Serializer):
    campuses = PublicId(Campus.objects.all(), many=True)


def campus_data(campus: Campus, *, classes: int = 0, students: int | None = None) -> dict:
    return {
        "id": str(campus.public_id),
        "name": campus.name,
        "code": campus.code,
        "address": campus.address,
        "phone": campus.phone,
        "head": campus.head,
        "active": campus.active,
        "classes": classes,
        "students": students,
    }

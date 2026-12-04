from django.utils import timezone
from rest_framework import serializers

from apps.exams.serializers import PublicId, ref
from apps.people.models import Staff, Student

from .models import MONEY, Boarder, Exeat, Hostel, RollMark, Room


class RoomSerializer(serializers.Serializer):
    id = serializers.CharField(required=False, allow_blank=True)
    name = serializers.CharField(max_length=40)
    beds = serializers.IntegerField(min_value=1, max_value=200)


class HostelSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=80, required=False)
    gender = serializers.ChoiceField(Hostel.Gender.values, required=False)
    master = PublicId(Staff.objects.all(), required=False, allow_null=True)
    staff = PublicId(Staff.objects.all(), many=True, required=False)
    fee = serializers.DecimalField(**MONEY, required=False, allow_null=True)
    notes = serializers.CharField(max_length=300, required=False, allow_blank=True)
    active = serializers.BooleanField(required=False)
    rooms = RoomSerializer(many=True, required=False)


class BoarderInputSerializer(serializers.Serializer):
    student = PublicId(Student.objects.all())
    hostel = PublicId(Hostel.objects.all())
    room = PublicId(Room.objects.all(), required=False, allow_null=True)
    bed = serializers.CharField(max_length=10, required=False, allow_blank=True)
    starts_on = serializers.DateField(required=False)
    over_capacity = serializers.BooleanField(default=False)


class BoarderUpdateSerializer(serializers.Serializer):
    hostel = PublicId(Hostel.objects.all(), required=False)
    room = PublicId(Room.objects.all(), required=False, allow_null=True)
    bed = serializers.CharField(max_length=10, required=False, allow_blank=True)
    over_capacity = serializers.BooleanField(default=False)


class EndStaySerializer(serializers.Serializer):
    on = serializers.DateField(required=False)


class ExeatInputSerializer(serializers.Serializer):
    student = PublicId(Student.objects.all())
    kind = serializers.ChoiceField(Exeat.Kind.values, default=Exeat.Kind.WEEKEND)
    reason = serializers.CharField(max_length=200, required=False, allow_blank=True)
    collected_by = serializers.CharField(max_length=100, required=False, allow_blank=True)
    leaves_at = serializers.DateTimeField()
    due_back_at = serializers.DateTimeField()


class ExeatUpdateSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(Exeat.Kind.values, required=False)
    reason = serializers.CharField(max_length=200, required=False, allow_blank=True)
    collected_by = serializers.CharField(max_length=100, required=False, allow_blank=True)
    leaves_at = serializers.DateTimeField(required=False)
    due_back_at = serializers.DateTimeField(required=False)


class RollQuerySerializer(serializers.Serializer):
    date = serializers.DateField(required=False)


class MarkSerializer(serializers.Serializer):
    student = PublicId(Student.objects.all())
    status = serializers.ChoiceField(RollMark.Status.values)


class RollInputSerializer(RollQuerySerializer):
    marks = MarkSerializer(many=True)
    submit = serializers.BooleanField(default=False)


def person(staff) -> dict | None:
    if staff is None:
        return None
    return {"id": str(staff.public_id), "full_name": staff.full_name, "phone": staff.phone}


def room_data(room: Room, *, taken: int | None = None) -> dict:
    return {
        "id": str(room.public_id),
        "name": room.name,
        "beds": room.beds,
        "taken": taken,
    }


def hostel_data(hostel: Hostel, *, boarders=None, beds=None, detail=False) -> dict:
    data = {
        "id": str(hostel.public_id),
        "name": hostel.name,
        "gender": hostel.gender,
        "gender_label": hostel.get_gender_display(),
        "master": person(hostel.master),
        "fee": f"{hostel.fee:.2f}" if hostel.fee is not None else None,
        "notes": hostel.notes,
        "active": hostel.active,
        "boarders": boarders,
        "beds": beds,
    }
    if detail:
        data["staff"] = [person(s) for s in hostel.staff.order_by("last_name", "first_name")]
    return data


def student_data(student, classes: dict) -> dict:
    school_class = classes.get(student.pk)
    return {
        "id": str(student.public_id),
        "full_name": student.full_name,
        "admission_number": student.admission_number,
        "class_name": school_class.name if school_class else "",
        "gender": student.gender,
    }


def boarder_data(boarder: Boarder, *, classes: dict) -> dict:
    return {
        "id": str(boarder.public_id),
        "student": student_data(boarder.student, classes),
        "hostel": ref(boarder.hostel, boarder.hostel.name),
        "room": ref(boarder.room, boarder.room.name) if boarder.room else None,
        "bed": boarder.bed,
        "starts_on": boarder.starts_on,
        "ends_on": boarder.ends_on,
    }


def exeat_data(exeat: Exeat, *, classes: dict) -> dict:
    status = exeat.status
    return {
        "id": str(exeat.public_id),
        "student": student_data(exeat.student, classes),
        "hostel": ref(exeat.hostel, exeat.hostel.name),
        "kind": exeat.kind,
        "kind_label": exeat.get_kind_display(),
        "reason": exeat.reason,
        "collected_by": exeat.collected_by,
        "leaves_at": exeat.leaves_at,
        "due_back_at": exeat.due_back_at,
        "left_at": exeat.left_at,
        "returned_at": exeat.returned_at,
        "status": status,
        "late": status == "out" and exeat.due_back_at < timezone.now(),
    }

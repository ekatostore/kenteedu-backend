from rest_framework import serializers

from apps.exams.serializers import PublicId, ref
from apps.people.models import Student

from .models import Incident, IncidentType


class IncidentInputSerializer(serializers.Serializer):
    students = serializers.ListField(
        child=PublicId(Student.objects.all()), min_length=1, max_length=60
    )
    incident_type = PublicId(IncidentType.objects.filter(active=True))
    occurred_on = serializers.DateField()
    occurred_at = serializers.TimeField(required=False, allow_null=True)
    location = serializers.CharField(max_length=120, required=False, allow_blank=True)
    description = serializers.CharField(max_length=4000)
    action = serializers.ChoiceField(Incident.Action.values, default=Incident.Action.NONE)
    action_notes = serializers.CharField(max_length=2000, required=False, allow_blank=True)
    suspended_from = serializers.DateField(required=False, allow_null=True)
    suspended_until = serializers.DateField(required=False, allow_null=True)
    shared_with_parents = serializers.BooleanField(required=False)


class IncidentUpdateSerializer(serializers.Serializer):
    incident_type = PublicId(IncidentType.objects.all(), required=False)
    occurred_on = serializers.DateField(required=False)
    occurred_at = serializers.TimeField(required=False, allow_null=True)
    location = serializers.CharField(max_length=120, required=False, allow_blank=True)
    description = serializers.CharField(max_length=4000, required=False)
    action = serializers.ChoiceField(Incident.Action.values, required=False)
    action_notes = serializers.CharField(max_length=2000, required=False, allow_blank=True)
    suspended_from = serializers.DateField(required=False, allow_null=True)
    suspended_until = serializers.DateField(required=False, allow_null=True)
    follow_up = serializers.CharField(max_length=2000, required=False, allow_blank=True)
    status = serializers.ChoiceField(Incident.Status.values, required=False)
    shared_with_parents = serializers.BooleanField(required=False)


class TypeSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=80, required=False)
    severity = serializers.ChoiceField(IncidentType.Severity.values, required=False)
    active = serializers.BooleanField(required=False)
    position = serializers.IntegerField(min_value=0, max_value=1000, required=False)


def type_data(kind: IncidentType) -> dict:
    return {
        "id": str(kind.public_id),
        "name": kind.name,
        "severity": kind.severity,
        "active": kind.active,
        "position": kind.position,
    }


def incident_data(incident: Incident, *, account, classes: dict, can_change: bool) -> dict:
    student = incident.student
    school_class = classes.get(student.pk)
    family = account.role.data_scope in {"own_children", "self"}
    return {
        "id": str(incident.public_id),
        "student": {
            "id": str(student.public_id),
            "full_name": student.full_name,
            "admission_number": student.admission_number,
            "class_name": school_class.name if school_class else "",
        },
        "incident_type": {
            **ref(incident.incident_type, incident.incident_type.name),
            "severity": incident.incident_type.severity,
        },
        "occurred_on": incident.occurred_on,
        "occurred_at": incident.occurred_at.strftime("%H:%M") if incident.occurred_at else None,
        "location": incident.location,
        "description": incident.description,
        "action": incident.action,
        "action_label": incident.get_action_display(),
        "action_notes": incident.action_notes,
        "suspended_from": incident.suspended_from,
        "suspended_until": incident.suspended_until,
        "status": incident.status,
        "follow_up": "" if family else incident.follow_up,
        "reported_by": None
        if family or incident.reported_by is None
        else incident.reported_by.user.full_name,
        "shared_with_parents": incident.shared_with_parents,
        "parents_told_at": incident.parents_told_at,
        "term": ref(incident.term, incident.term.name) if incident.term else None,
        "can_change": can_change,
    }

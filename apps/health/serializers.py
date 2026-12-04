from rest_framework import serializers

from apps.exams.serializers import PublicId
from apps.people.models import Student

from .models import ClinicVisit


class VisitInputSerializer(serializers.Serializer):
    student = PublicId(Student.objects.all())
    visited_at = serializers.DateTimeField(required=False)
    complaint = serializers.CharField(max_length=2000)
    temperature = serializers.DecimalField(
        max_digits=4, decimal_places=1, required=False, allow_null=True
    )
    treatment = serializers.CharField(max_length=2000, required=False, allow_blank=True)
    medication = serializers.CharField(max_length=1000, required=False, allow_blank=True)
    outcome = serializers.ChoiceField(
        ClinicVisit.Outcome.values, default=ClinicVisit.Outcome.BACK_TO_CLASS
    )
    referred_to = serializers.CharField(max_length=120, required=False, allow_blank=True)
    guardian_contacted = serializers.BooleanField(required=False)
    notes = serializers.CharField(max_length=2000, required=False, allow_blank=True)
    shared_with_parents = serializers.BooleanField(required=False)


class VisitUpdateSerializer(VisitInputSerializer):
    student = None
    complaint = serializers.CharField(max_length=2000, required=False)
    outcome = serializers.ChoiceField(ClinicVisit.Outcome.values, required=False)


def visit_data(visit: ClinicVisit, *, classes: dict, full: bool, can_change: bool) -> dict:
    """`full`: the nurse and admins also see the treatment, medication and notes."""
    student = visit.student
    school_class = classes.get(student.pk)
    return {
        "id": str(visit.public_id),
        "student": {
            "id": str(student.public_id),
            "full_name": student.full_name,
            "admission_number": student.admission_number,
            "class_name": school_class.name if school_class else "",
        },
        "visited_at": visit.visited_at,
        "complaint": visit.complaint,
        "temperature": f"{visit.temperature:.1f}" if visit.temperature is not None else None,
        "treatment": visit.treatment if full else None,
        "medication": visit.medication if full else None,
        "notes": visit.notes if full else None,
        "outcome": visit.outcome,
        "outcome_label": visit.get_outcome_display(),
        "referred_to": visit.referred_to,
        "guardian_contacted": visit.guardian_contacted,
        "recorded_by": visit.recorded_by.user.full_name if visit.recorded_by and full else None,
        "shared_with_parents": visit.shared_with_parents,
        "parents_told_at": visit.parents_told_at,
        "can_change": can_change,
    }

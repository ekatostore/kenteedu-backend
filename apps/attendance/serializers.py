from rest_framework import serializers

from apps.academics.models import GradeLevel, SchoolClass
from apps.access.serializers import initials
from apps.people.models import Student

from . import rules
from .models import AttendanceSettings


class PublicId(serializers.SlugRelatedField):
    def __init__(self, queryset, **kwargs):
        super().__init__(slug_field="public_id", queryset=queryset, **kwargs)


class SettingsSerializer(serializers.ModelSerializer):
    sessions_label = serializers.CharField(source="get_sessions_display", read_only=True)

    class Meta:
        model = AttendanceSettings
        fields = [
            "sessions",
            "sessions_label",
            "target_rate",
            "follow_up_below",
            "sms_absent_default",
            "change_window_days",
        ]
        extra_kwargs = {
            "target_rate": {"min_value": 50, "max_value": 100},
            "follow_up_below": {"min_value": 50, "max_value": 100},
            "change_window_days": {"min_value": 0, "max_value": 60},
        }


class SheetQuerySerializer(serializers.Serializer):
    school_class = PublicId(SchoolClass.objects.all())
    date = serializers.DateField()
    session = serializers.ChoiceField(list(rules.SESSIONS), default="morning")


class MarkInputSerializer(serializers.Serializer):
    student = PublicId(Student.objects.all())
    status = serializers.ChoiceField(list(rules.STATUSES))
    note = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")


class SaveRegisterSerializer(SheetQuerySerializer):
    marks = MarkInputSerializer(many=True, max_length=200)
    submit = serializers.BooleanField(default=False, help_text="false = Save draft")
    send_sms = serializers.BooleanField(
        required=False,
        help_text="Text guardians of absent students (default: the school's setting)",
    )
    # Offline sync (P1). The app sends what it last saw, so a register someone else changed
    # in the meantime answers 409 register_changed instead of being overwritten.
    base_updated_at = serializers.DateTimeField(
        required=False,
        allow_null=True,
        help_text="register.updated_at when the marks were taken (null: there was none)",
    )
    offline = serializers.BooleanField(
        default=False, help_text="Taken without a connection and sent later"
    )
    force = serializers.BooleanField(default=False, help_text="Keep mine (after a conflict)")


def _stand_in(register, school_class) -> bool:
    """Taken by someone other than the class's class teacher (an admin covering)."""
    lead = school_class.class_teacher
    return bool(register.taken_by_id and lead and register.taken_by_id != lead.user_id)


def sheet_data(school_class, day, session, sheet: dict) -> dict:
    register = sheet["register"]
    lead = school_class.class_teacher
    return {
        "school_class": {
            "id": str(school_class.public_id),
            "name": school_class.name,
            # Who takes this class's registers; anyone else saving one stands in for them.
            "class_teacher": lead.user.full_name if lead else None,
        },
        "date": day,
        "session": session,
        "session_label": rules.SESSIONS[session],
        "register": {
            "id": str(register.public_id),
            "status": register.status,
            "submitted_at": register.submitted_at,
            "taken_by": register.taken_by.full_name if register.taken_by else None,
            "stand_in": _stand_in(register, school_class),
            "updated_at": register.updated_at,
        }
        if register
        else None,
        "rows": [
            {
                "student": {
                    "id": str(row["student"].public_id),
                    "full_name": row["student"].short_name,
                    "initials": initials(row["student"].short_name),
                    "admission_number": row["student"].admission_number,
                },
                "status": row["status"],
                "note": row["note"],
            }
            for row in sheet["rows"]
        ],
        "summary": sheet["summary"],
        "statuses": [
            {"key": k, "label": v, "letter": rules.LETTERS[k]} for k, v in rules.STATUSES.items()
        ],
    }


class HistoryQuerySerializer(serializers.Serializer):
    school_class = PublicId(SchoolClass.objects.all())
    start = serializers.DateField(required=False)
    end = serializers.DateField(required=False)


class ReportQuerySerializer(serializers.Serializer):
    term = serializers.UUIDField(required=False)
    period = serializers.ChoiceField(
        ["this_week", "this_month", "this_term", "custom"], default="this_term"
    )
    level = PublicId(GradeLevel.objects.all(), required=False)
    school_class = PublicId(SchoolClass.objects.all(), required=False)
    start = serializers.DateField(required=False)
    end = serializers.DateField(required=False)

"""Console views of join requests (screens 11, 12, 16)."""

from rest_framework import serializers

from apps.console.serializers import staff_ref
from apps.core.ghana import format_ghana_phone

from . import options, stages
from .estimates import estimates_for
from .models import Demo, OnboardingNote, OnboardingRequest


def _owner(obj: OnboardingRequest):
    return staff_ref(obj.owner)


class RequestListItemSerializer(serializers.ModelSerializer):
    """One row on screen 11."""

    id = serializers.UUIDField(source="public_id")
    stage = serializers.CharField(source="status")
    stage_label = serializers.CharField(source="get_status_display")
    contact_role_label = serializers.SerializerMethodField()
    student_band_label = serializers.SerializerMethodField()
    plan_label = serializers.SerializerMethodField()
    owner = serializers.SerializerMethodField()
    received_at = serializers.DateTimeField(source="created_at")

    class Meta:
        model = OnboardingRequest
        fields = [
            "id",
            "reference",
            "school_name",
            "city",
            "region",
            "contact_name",
            "contact_role_label",
            "student_band",
            "student_band_label",
            "plan",
            "plan_label",
            "received_at",
            "stage",
            "stage_label",
            "owner",
        ]

    def get_contact_role_label(self, obj) -> str:
        return options.label(options.CONTACT_ROLES, obj.contact_role)

    def get_student_band_label(self, obj) -> str:
        return options.label(options.STUDENT_BANDS, obj.student_band)

    def get_plan_label(self, obj) -> str:
        return options.label(options.PLAN_CHOICES, obj.plan)

    def get_owner(self, obj) -> dict | None:
        return _owner(obj)


class DemoSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="public_id", read_only=True)
    method_label = serializers.CharField(source="get_method_display", read_only=True)
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    host = serializers.SerializerMethodField()
    ends_at = serializers.DateTimeField(read_only=True)

    class Meta:
        model = Demo
        fields = [
            "id",
            "method",
            "method_label",
            "starts_at",
            "ends_at",
            "duration_minutes",
            "host",
            "meeting_link",
            "status",
            "status_label",
            "school_notified",
        ]

    def get_host(self, demo) -> dict | None:
        return staff_ref(demo.host)


class NoteSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="public_id", read_only=True)
    author = serializers.SerializerMethodField()

    class Meta:
        model = OnboardingNote
        fields = ["id", "body", "author", "created_at"]

    def get_author(self, note) -> dict | None:
        return staff_ref(note.author)


class RequestDetailSerializer(RequestListItemSerializer):
    """Everything on screen 12."""

    school_type_label = serializers.SerializerMethodField()
    campuses_label = serializers.SerializerMethodField()
    contact_phone_display = serializers.SerializerMethodField()
    current_system_label = serializers.SerializerMethodField()
    start_term_label = serializers.SerializerMethodField()
    optional_module_labels = serializers.ListField(read_only=True)
    contact_method_label = serializers.SerializerMethodField()
    preferred_time_label = serializers.SerializerMethodField()
    next_stages = serializers.SerializerMethodField()
    estimates = serializers.SerializerMethodField()
    demos = DemoSerializer(many=True, read_only=True)
    pipeline = serializers.SerializerMethodField()

    class Meta(RequestListItemSerializer.Meta):
        fields = [
            *RequestListItemSerializer.Meta.fields,
            "school_type",
            "school_type_label",
            "campuses",
            "campuses_label",
            "website",
            "contact_role",
            "contact_phone",
            "contact_phone_display",
            "contact_email",
            "whatsapp_ok",
            "optional_modules",
            "optional_module_labels",
            "current_system",
            "current_system_label",
            "start_term",
            "start_term_label",
            "contact_method",
            "contact_method_label",
            "preferred_date",
            "preferred_time",
            "preferred_time_label",
            "notes",
            "decline_reason",
            "next_stages",
            "pipeline",
            "estimates",
            "demos",
            "updated_at",
        ]

    def get_school_type_label(self, obj) -> str:
        return options.label(options.SCHOOL_TYPES, obj.school_type)

    def get_campuses_label(self, obj) -> str:
        return options.label(options.CAMPUS_COUNTS, obj.campuses)

    def get_contact_phone_display(self, obj) -> str:
        return format_ghana_phone(obj.contact_phone)

    def get_current_system_label(self, obj) -> str:
        return options.label(options.CURRENT_SYSTEMS, obj.current_system)

    def get_start_term_label(self, obj) -> str:
        return options.label(options.START_TERMS, obj.start_term)

    def get_contact_method_label(self, obj) -> str:
        return options.label(options.CONTACT_METHODS, obj.contact_method)

    def get_preferred_time_label(self, obj) -> str:
        return options.label(options.CALL_TIMES, obj.preferred_time)

    def get_next_stages(self, obj) -> list[dict]:
        return [{"stage": s, "label": stages.label(s)} for s in stages.next_stages(obj.status)]

    def get_pipeline(self, obj) -> list[dict]:
        """The stepper across the top of screen 12."""
        order = [
            stages.NEW,
            stages.CONTACTED,
            stages.DEMO_BOOKED,
            stages.APPROVED,
            stages.SCHOOL_CREATED,
        ]
        reached = {
            stages.NEW: obj.created_at,
            stages.CONTACTED: obj.contacted_at,
            stages.DEMO_BOOKED: obj.demo_booked_at,
            stages.APPROVED: obj.approved_at,
            stages.SCHOOL_CREATED: obj.school_created_at,
        }
        return [
            {
                "stage": stage,
                "label": stages.label(stage),
                "reached_at": reached[stage],
                "current": obj.status == stage,
            }
            for stage in order
        ]

    def get_estimates(self, obj) -> list[dict]:
        return [
            {
                "plan": estimate.plan,
                "students": estimate.students,
                "price_per_student": estimate.price_per_student,
                "per": estimate.per,
                "total": estimate.total,
                "currency": "GHS",
                "sentence": estimate.sentence,
            }
            for estimate in estimates_for(obj.student_band, obj.plan)
        ]


class AssignSerializer(serializers.Serializer):
    owner = serializers.CharField(
        allow_null=True,
        allow_blank=True,
        help_text='"me", a team member\'s id, or null to unassign.',
    )


class TransitionSerializer(serializers.Serializer):
    to = serializers.ChoiceField(
        stages.CHOICES, error_messages={"invalid_choice": "Choose a stage."}
    )
    expected_stage = serializers.ChoiceField(
        stages.CHOICES,
        required=False,
        help_text="The stage you were looking at. If it has changed since, you get 409.",
    )
    reason = serializers.CharField(required=False, allow_blank=True, max_length=1000)


class NoteCreateSerializer(serializers.Serializer):
    body = serializers.CharField(max_length=2000)


class DemoCreateSerializer(serializers.Serializer):
    method = serializers.ChoiceField(Demo.Method.choices)
    date = serializers.DateField(input_formats=["%Y-%m-%d"])
    start_time = serializers.TimeField(input_formats=["%H:%M"])
    duration_minutes = serializers.ChoiceField([30, 45, 60])
    host = serializers.UUIDField(help_text="A team member's id.")
    meeting_link = serializers.URLField(required=False, allow_blank=True, max_length=300)
    notify_school = serializers.BooleanField(default=True)
    move_to_demo_booked = serializers.BooleanField(default=True)

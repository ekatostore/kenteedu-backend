import re

from rest_framework import serializers

from apps.core.ghana import REGIONS, format_ghana_phone
from apps.core.serializers import GhanaPhoneField
from apps.onboarding.options import SCHOOL_TYPES

from .models import SchoolProfile

_COLOUR = re.compile(r"^#[0-9A-Fa-f]{6}$")
_DIGITAL_ADDRESS = re.compile(r"^[A-Z]{2}-\d{3,4}-\d{3,4}$")
DATE_FORMATS = {
    "d_mmm_yyyy": "23 Nov 2026",
    "dd_mm_yyyy": "23/11/2026",
    "yyyy_mm_dd": "2026-11-23",
}
TIME_ZONES = ("Africa/Accra",)


class ProfileSerializer(serializers.ModelSerializer):
    """Wizard step 1 and Settings → General."""

    phone = GhanaPhoneField(required=False, empty_message="Enter the school’s phone number.")
    phone_display = serializers.SerializerMethodField()
    school_type = serializers.ChoiceField(
        [v for v, _ in SCHOOL_TYPES], required=False, allow_blank=True
    )
    region = serializers.ChoiceField(REGIONS, required=False, allow_blank=True)
    date_format = serializers.ChoiceField(list(DATE_FORMATS), required=False)
    time_zone = serializers.ChoiceField(TIME_ZONES, required=False)
    has_logo = serializers.SerializerMethodField()

    class Meta:
        model = SchoolProfile
        fields = [
            "name",
            "short_name",
            "school_type",
            "ownership",
            "motto",
            "year_founded",
            "email",
            "phone",
            "phone_display",
            "website",
            "region",
            "city",
            "digital_address",
            "street_address",
            "primary_colour",
            "accent_colour",
            "report_footer",
            "time_zone",
            "date_format",
            "sms_sender_name",
            "has_logo",
        ]
        extra_kwargs = {
            "name": {"min_length": 2},
            "email": {"required": False},
        }

    def get_phone_display(self, record) -> str:
        return format_ghana_phone(record.phone) if record.phone else ""

    def get_has_logo(self, record) -> bool:
        from .services.profile import current_logo

        return current_logo() is not None

    def validate_email(self, value):
        return value.lower()

    def validate_year_founded(self, value):
        from django.utils import timezone

        if value is not None and not (1800 <= value <= timezone.localdate().year):
            raise serializers.ValidationError("Enter the year the school was founded.")
        return value

    def validate_digital_address(self, value):
        value = value.strip().upper()
        if value and not _DIGITAL_ADDRESS.match(value):
            raise serializers.ValidationError("Use the GhanaPost GPS format, like GA-492-7781.")
        return value

    def validate_sms_sender_name(self, value):
        value = value.strip()
        if value and not re.fullmatch(r"[A-Za-z0-9 ]{3,11}", value):
            raise serializers.ValidationError("Use 3–11 letters or numbers.")
        return value

    def _colour(self, value):
        if not _COLOUR.match(value):
            raise serializers.ValidationError("Use a colour like #123B2A.")
        return value.upper()

    validate_primary_colour = _colour
    validate_accent_colour = _colour

    def validate_short_name(self, value):
        return value.strip().upper()


class ModulesSerializer(serializers.Serializer):
    enabled = serializers.ListField(child=serializers.CharField(max_length=20), max_length=20)


class TeamRowSerializer(serializers.Serializer):
    full_name = serializers.CharField(max_length=150, allow_blank=True, required=False)
    identifier = serializers.CharField(max_length=200, allow_blank=True, required=False)
    role = serializers.CharField(max_length=40, allow_blank=True, required=False)


class TeamSerializer(serializers.Serializer):
    rows = TeamRowSerializer(many=True, max_length=200)


class LaunchSerializer(serializers.Serializer):
    confirm = serializers.BooleanField(default=False)

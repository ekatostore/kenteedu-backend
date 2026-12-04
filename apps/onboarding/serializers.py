"""Validation for POST /api/v1/onboarding/requests/.

The body matches the website's toApiPayload() (src/features/join-request/submit.ts) and the
messages match its form, so an error from here reads the same as one from the browser.
"""

import re
from datetime import timedelta

from django.utils import timezone
from rest_framework import serializers

from apps.core.ghana import REGIONS, is_weekend
from apps.core.serializers import (
    ChoiceWithMessageField,
    GhanaPhoneField,
    MetaSerializer,
    OptionalTextField,
    TrimmedTextField,
)

from . import options

MAX_DAYS_AHEAD = 90
_WEB_ADDRESS = re.compile(r"^(https?://)?[\w-]+(\.[\w-]+)+(/\S*)?$", re.IGNORECASE)


class WebAddressField(OptionalTextField):
    def __init__(self, **kwargs):
        super().__init__(max_length=200, **kwargs)

    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        if value == "":
            return ""
        if not _WEB_ADDRESS.match(value):
            raise serializers.ValidationError("Enter a web address, like accragrace.edu.gh")
        return value if re.match(r"^https?://", value, re.IGNORECASE) else f"https://{value}"


class OptionalChoiceField(serializers.ChoiceField):
    """A select where "", null or a missing value means "not answered" (stored as "")."""

    def __init__(self, choices, **kwargs):
        kwargs.setdefault("required", False)
        kwargs.setdefault("allow_blank", True)
        kwargs.setdefault("allow_null", True)
        super().__init__(choices, **kwargs)

    def validate_empty_values(self, data):
        if data is None:
            return (True, "")
        return super().validate_empty_values(data)


class PreferredDateField(serializers.DateField):
    """Optional call date: a working day from today up to three months ahead (Ghana time)."""

    default_error_messages = {"invalid": "Choose a date from the calendar."}

    def __init__(self, **kwargs):
        kwargs.setdefault("required", False)
        kwargs.setdefault("allow_null", True)
        super().__init__(input_formats=["%Y-%m-%d"], **kwargs)

    def validate_empty_values(self, data):
        if data == "":
            return (True, None)
        return super().validate_empty_values(data)

    def to_internal_value(self, value):
        day = super().to_internal_value(value)
        today = timezone.localdate()
        if day < today:
            raise serializers.ValidationError("Choose today or a later date.")
        if day > today + timedelta(days=MAX_DAYS_AHEAD):
            raise serializers.ValidationError("Choose a date in the next 3 months.")
        if is_weekend(day):
            raise serializers.ValidationError(
                "We call on working days — choose a date from Monday to Friday."
            )
        return day


class SchoolSerializer(serializers.Serializer):
    name = TrimmedTextField(empty_message="Enter your school’s name.", max_length=120)
    type = ChoiceWithMessageField(options.SCHOOL_TYPES, message="Choose the type of school.")
    region = ChoiceWithMessageField(REGIONS, message="Choose your region.")
    city = TrimmedTextField(empty_message="Enter your city or town.", max_length=80)
    student_band = ChoiceWithMessageField(
        options.STUDENT_BANDS, message="Choose how many students you have."
    )
    campuses = ChoiceWithMessageField(
        options.CAMPUS_COUNTS, message="Choose how many campuses you have."
    )
    website = WebAddressField()


class ContactSerializer(serializers.Serializer):
    full_name = TrimmedTextField(empty_message="Enter your full name.", max_length=100)
    role = ChoiceWithMessageField(options.CONTACT_ROLES, message="Choose your role.")
    phone = GhanaPhoneField()
    email = serializers.EmailField(
        max_length=254,
        error_messages={
            "required": "Enter your email address.",
            "blank": "Enter your email address.",
            "null": "Enter your email address.",
            "invalid": "Enter an email address like name@school.edu.gh.",
            "max_length": "Enter an email address like name@school.edu.gh.",
        },
    )
    whatsapp_ok = serializers.BooleanField(required=False, default=False)

    def validate_email(self, value: str) -> str:
        return value.lower()


class NeedsSerializer(serializers.Serializer):
    plan = ChoiceWithMessageField(options.PLAN_CHOICES, message="Choose a plan, or “Not sure yet”.")
    optional_modules = serializers.ListField(
        child=serializers.CharField(max_length=40), required=False, default=list, max_length=30
    )
    current_system = OptionalChoiceField(options.CURRENT_SYSTEMS)
    start_term = OptionalChoiceField(options.START_TERMS)

    def validate_optional_modules(self, value: list[str]) -> list[str]:
        # Like the website: unknown ids are dropped quietly, duplicates removed, order kept.
        seen: list[str] = []
        for module_id in value:
            if module_id in options.OPTIONAL_MODULE_IDS and module_id not in seen:
                seen.append(module_id)
        return seen


class CallSerializer(serializers.Serializer):
    method = ChoiceWithMessageField(
        options.CONTACT_METHODS, message="Choose how you’d like to talk to us."
    )
    preferred_date = PreferredDateField()
    preferred_time = ChoiceWithMessageField(
        options.CALL_TIMES, message="Choose a time of day for the call."
    )
    notes = OptionalTextField(max_length=1000)


class OnboardingRequestSerializer(serializers.Serializer):
    school = SchoolSerializer()
    contact = ContactSerializer()
    needs = NeedsSerializer()
    call = CallSerializer()
    consent = serializers.BooleanField(
        error_messages={
            "required": "Please agree so our team can contact you.",
            "null": "Please agree so our team can contact you.",
            "invalid": "Please agree so our team can contact you.",
        }
    )
    meta = MetaSerializer(required=False)

    def validate_consent(self, value: bool) -> bool:
        if value is not True:
            raise serializers.ValidationError("Please agree so our team can contact you.")
        return value

    def validate(self, attrs):
        if attrs["call"]["method"] == "visit" and attrs["school"]["region"] != options.VISIT_REGION:
            raise serializers.ValidationError(
                {
                    "call": {
                        "method": [
                            "School visits are only available in Greater Accra for now. "
                            "Choose a call or an online demo."
                        ]
                    }
                }
            )
        return attrs


class OnboardingReceiptSerializer(serializers.Serializer):
    """What the website gets back."""

    reference = serializers.CharField(help_text="Shown to the school, e.g. REQ-2026-0148.")
    confirmation_channels = serializers.ListField(
        child=serializers.ChoiceField(["sms", "email"]),
        help_text="How the school will be sent its confirmation.",
    )

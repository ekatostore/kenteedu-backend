"""Validation for POST /api/v1/contact/messages/ (src/features/contact/submit.ts)."""

from rest_framework import serializers

from apps.core.ghana import is_ghana_phone, to_e164_ghana_phone
from apps.core.serializers import (
    ChoiceWithMessageField,
    MetaSerializer,
    OptionalTextField,
)

from .options import TOPICS

MESSAGE_MAX = 2_000
_email = serializers.EmailField()


class NameField(serializers.CharField):
    def __init__(self, **kwargs):
        message = "Enter your name."
        super().__init__(
            trim_whitespace=True,
            error_messages={"required": message, "blank": message, "null": message},
            **kwargs,
        )

    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        if len(value) < 2:
            raise serializers.ValidationError("Enter your name.")
        if len(value) > 120:
            raise serializers.ValidationError("Your name must be 120 characters or fewer.")
        return value


class ReplyToField(serializers.CharField):
    """An email address or a Ghana phone number. Returns (channel, normalised value)."""

    EMPTY = "Enter an email address or phone number so we can reply."

    def __init__(self, **kwargs):
        super().__init__(
            trim_whitespace=True,
            error_messages={"required": self.EMPTY, "blank": self.EMPTY, "null": self.EMPTY},
            **kwargs,
        )

    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        if "@" in value:
            try:
                _email.run_validation(value)
            except serializers.ValidationError:
                raise serializers.ValidationError(
                    "Enter an email address in the correct format, like name@example.com."
                ) from None
            if len(value) > 254:
                raise serializers.ValidationError("That email address is too long.")
            return ("email", value.lower())
        if not is_ghana_phone(value):
            raise serializers.ValidationError(
                "Enter an email address, or a Ghana phone number like 024 123 4567."
            )
        return ("phone", to_e164_ghana_phone(value))

    def to_representation(self, value):
        return value[1] if isinstance(value, tuple) else value


class MessageField(serializers.CharField):
    def __init__(self, **kwargs):
        short = "Tell us a little more — at least 10 characters."
        super().__init__(
            trim_whitespace=True,
            error_messages={"required": short, "blank": short, "null": short},
            **kwargs,
        )

    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        if len(value) < 10:
            raise serializers.ValidationError("Tell us a little more — at least 10 characters.")
        if len(value) > MESSAGE_MAX:
            raise serializers.ValidationError("Keep your message under 2,000 characters.")
        return value


class ContactMessageSerializer(serializers.Serializer):
    full_name = NameField()
    # The website also sends reply_channel; the API works it out from reply_to itself.
    reply_channel = serializers.CharField(required=False, allow_blank=True, write_only=True)
    reply_to = ReplyToField()
    school_name = OptionalTextField(
        max_length=160, too_long_message="The school name must be 160 characters or fewer."
    )
    topic = ChoiceWithMessageField(TOPICS, message="Choose what your message is about.")
    message = MessageField()
    meta = MetaSerializer(required=False)


class ContactReceiptSerializer(serializers.Serializer):
    reference = serializers.CharField(help_text="Shown to the person, e.g. MSG-2026-0412.")

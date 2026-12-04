"""Serializer fields shared by the API's apps. Messages match the frontend's forms."""

from rest_framework import serializers

from .ghana import to_e164_ghana_phone


class TrimmedTextField(serializers.CharField):
    """Required text with one clear message for empty, too short and too long."""

    def __init__(self, *, empty_message: str, max_length: int, min_length: int = 2, **kwargs):
        self.empty_message = empty_message
        self.min_text_length = min_length
        self.max_text_length = max_length
        kwargs.setdefault("trim_whitespace", True)
        kwargs.setdefault("error_messages", {})
        kwargs["error_messages"].setdefault("required", empty_message)
        kwargs["error_messages"].setdefault("blank", empty_message)
        kwargs["error_messages"].setdefault("null", empty_message)
        super().__init__(**kwargs)

    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        if len(value) < self.min_text_length:
            raise serializers.ValidationError("That looks too short.")
        if len(value) > self.max_text_length:
            raise serializers.ValidationError(f"Use {self.max_text_length} characters or fewer.")
        return value


class OptionalTextField(serializers.CharField):
    """Optional text: missing, null and "" all become "" (stored as an empty string)."""

    def __init__(self, *, max_length: int, too_long_message: str | None = None, **kwargs):
        self.max_text_length = max_length
        self.too_long_message = too_long_message or f"Use {max_length:,} characters or fewer."
        kwargs.setdefault("required", False)
        kwargs.setdefault("allow_blank", True)
        kwargs.setdefault("allow_null", True)
        kwargs.setdefault("trim_whitespace", True)
        super().__init__(**kwargs)

    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        if len(value) > self.max_text_length:
            raise serializers.ValidationError(self.too_long_message)
        return value

    def validate_empty_values(self, data):
        if data is None:
            return (True, "")
        return super().validate_empty_values(data)


class GhanaPhoneField(serializers.CharField):
    """A Ghana phone number in any common format, stored as E.164 (+233...)."""

    default_error_messages = {
        "invalid_phone": "Enter a Ghana phone number, like 024 813 5520.",
    }

    def __init__(self, *, empty_message: str = "Enter a phone number we can call.", **kwargs):
        kwargs.setdefault("error_messages", {})
        kwargs["error_messages"].setdefault("required", empty_message)
        kwargs["error_messages"].setdefault("blank", empty_message)
        kwargs["error_messages"].setdefault("null", empty_message)
        super().__init__(max_length=32, **kwargs)

    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        e164 = to_e164_ghana_phone(value)
        if e164 is None:
            self.fail("invalid_phone")
        return e164


class ChoiceWithMessageField(serializers.ChoiceField):
    """A choice field whose every failure (missing, blank, unknown) shows one message."""

    def __init__(self, choices, *, message: str, **kwargs):
        kwargs.setdefault("error_messages", {})
        for key in ("required", "null", "invalid_choice"):
            kwargs["error_messages"].setdefault(key, message)
        super().__init__(choices, **kwargs)

    def to_internal_value(self, data):
        if data == "" and not self.allow_blank:
            self.fail("invalid_choice", input=data)
        return super().to_internal_value(data)


class MetaSerializer(serializers.Serializer):
    """Optional bot-check values sent by the website (see apps.core.antispam)."""

    honeypot = serializers.CharField(required=False, allow_blank=True, max_length=500)
    elapsed_ms = serializers.IntegerField(required=False, min_value=0)

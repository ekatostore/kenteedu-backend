from django.conf import settings
from rest_framework import serializers

from apps.tenancy.hosts import RESERVED_SLUGS

from . import roles
from .models import PlatformSettings, StaffAccount, StaffSetupLink


class StaffRefSerializer(serializers.Serializer):
    """A person as shown in lists: owner, host, author."""

    id = serializers.UUIDField(source="public_id", read_only=True)
    full_name = serializers.CharField(source="user.full_name", read_only=True)


def staff_ref(user) -> dict | None:
    """The same shape from a User (owners, hosts and authors are stored as users)."""
    if user is None:
        return None
    account = getattr(user, "staff_account", None)
    return {"id": str(account.public_id) if account else None, "full_name": user.full_name}


# --- auth ----------------------------------------------------------------------------------


class SignInSerializer(serializers.Serializer):
    email = serializers.EmailField(
        error_messages={"required": "Enter your work email.", "blank": "Enter your work email."}
    )
    password = serializers.CharField(
        trim_whitespace=False,
        max_length=256,
        error_messages={"required": "Enter your password.", "blank": "Enter your password."},
    )
    code = serializers.CharField(
        max_length=12,
        error_messages={
            "required": "Enter the 6-digit code from your authenticator app.",
            "blank": "Enter the 6-digit code from your authenticator app.",
        },
    )


class MeSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="public_id")
    full_name = serializers.CharField(source="user.full_name")
    email = serializers.EmailField(source="user.email")
    role_label = serializers.CharField()
    permissions = serializers.SerializerMethodField()
    two_step_enabled = serializers.BooleanField()

    class Meta:
        model = StaffAccount
        fields = [
            "id",
            "full_name",
            "email",
            "role",
            "role_label",
            "permissions",
            "two_step_enabled",
            "last_seen_at",
        ]

    def get_permissions(self, account: StaffAccount) -> list[str]:
        return sorted(account.permissions)


class SetupTokenSerializer(serializers.Serializer):
    token = serializers.CharField(max_length=200)


class SetupCompleteSerializer(SetupTokenSerializer):
    full_name = serializers.CharField(max_length=150, required=False, allow_blank=True)
    password = serializers.CharField(trim_whitespace=False, max_length=256)
    code = serializers.CharField(max_length=12)


# --- team ----------------------------------------------------------------------------------


class TeamMemberSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="public_id")
    full_name = serializers.CharField(source="user.full_name")
    email = serializers.EmailField(source="user.email")
    role_label = serializers.CharField()
    can_do = serializers.SerializerMethodField()
    two_step_enabled = serializers.BooleanField()
    locked = serializers.SerializerMethodField()
    last_active_at = serializers.DateTimeField(source="last_seen_at")

    class Meta:
        model = StaffAccount
        fields = [
            "id",
            "full_name",
            "email",
            "role",
            "role_label",
            "can_do",
            "two_step_enabled",
            "is_active",
            "locked",
            "last_active_at",
        ]

    def get_can_do(self, account: StaffAccount) -> str:
        info = roles.ROLES.get(account.role)
        return info.summary if info else ""

    def get_locked(self, account: StaffAccount) -> bool:
        return account.is_locked()


class InvitationSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="public_id")
    role_label = serializers.CharField(source="get_role_display")
    invited_by = serializers.CharField(source="created_by.full_name", default=None)
    expired = serializers.SerializerMethodField()

    class Meta:
        model = StaffSetupLink
        fields = [
            "id",
            "email",
            "full_name",
            "role",
            "role_label",
            "invited_by",
            "created_at",
            "expires_at",
            "expired",
        ]

    def get_expired(self, link: StaffSetupLink) -> bool:
        return not link.is_usable()


class InviteSerializer(serializers.Serializer):
    email = serializers.EmailField(
        error_messages={"required": "Enter their work email.", "blank": "Enter their work email."}
    )
    full_name = serializers.CharField(
        min_length=2,
        max_length=150,
        error_messages={"required": "Enter their full name.", "blank": "Enter their full name."},
    )
    role = serializers.ChoiceField(
        roles.ROLE_CHOICES, error_messages={"invalid_choice": "Choose a role."}
    )


class RoleSerializer(serializers.Serializer):
    role = serializers.ChoiceField(
        roles.ROLE_CHOICES, error_messages={"invalid_choice": "Choose a role."}
    )


# --- settings ------------------------------------------------------------------------------


class PlatformSettingsSerializer(serializers.ModelSerializer):
    onboarding_alert_emails = serializers.ListField(
        child=serializers.EmailField(), max_length=20, required=False
    )
    lockout_threshold = serializers.IntegerField(min_value=3, max_value=10, required=False)
    messaging = serializers.SerializerMethodField()
    domains = serializers.SerializerMethodField()
    updated_by = serializers.CharField(source="updated_by.full_name", default=None, read_only=True)

    class Meta:
        model = PlatformSettings
        fields = [
            "company_name",
            "company_tin",
            "support_phone",
            "support_email",
            "onboarding_alert_emails",
            "custom_domains_enabled",
            "support_sign_in_requires_school_approval",
            "support_sign_in_super_admin_only",
            "require_two_step_for_school_admins",
            "lockout_threshold",
            "messaging",
            "domains",
            "updated_at",
            "updated_by",
        ]
        read_only_fields = ["updated_at"]

    def get_messaging(self, _obj) -> dict:
        """Providers are chosen in environment variables, so they're read-only here."""
        return {
            "sms_provider": "Arkesel",
            "sms_sender_id": settings.ARKESEL_SENDER_ID,
            "email_provider": "Resend",
            "from_address": settings.DEFAULT_FROM_EMAIL,
        }

    def get_domains(self, _obj) -> dict:
        return {
            "base_domain": settings.TENANT_ROOT_DOMAIN,
            "reserved_subdomains": sorted(RESERVED_SLUGS),
        }

    def validate_onboarding_alert_emails(self, value: list[str]) -> list[str]:
        unique: list[str] = []
        for email in value:
            if email.lower() not in unique:
                unique.append(email.lower())
        return unique

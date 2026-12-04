from rest_framework import serializers

from apps.core.ghana import format_ghana_phone
from apps.core.serializers import GhanaPhoneField

from . import permissions as catalogue
from .models import DeviceSession, Role, SchoolAccount


def initials(name: str) -> str:
    parts = [p for p in name.replace("-", " ").split() if p]
    if not parts:
        return "?"
    return (parts[0][0] + (parts[-1][0] if len(parts) > 1 else "")).upper()


def _billing_notice(school) -> dict | None:
    import logging

    from apps.billing.services.school import notice

    try:
        return notice(school)
    except Exception:  # the banner must never stop the app from loading
        logging.getLogger(__name__).exception("Billing notice failed for %s", school.slug)
        return None


# What everyone else sees while the school is read-only: no plan, invoice or amount, which
# are the school's business with KenteEdu, not its teachers' or parents'.
PAUSED_NOTICE = {
    "kind": "paused",
    "title": "Changes are paused for now",
    "message": "You can still view and download everything, but nothing new can be saved at "
    "the moment. The school is sorting it out.",
    "action": "",
}


def _notice_for(school, manages_billing: bool) -> dict | None:
    """The subscription banner is for the people who pay KenteEdu (School Admins with
    Settings → edit). Others only hear that changes are paused, while that's so."""
    if manages_billing:
        return _billing_notice(school)
    return dict(PAUSED_NOTICE) if school.status == "read_only" else None


def account_summary(account: SchoolAccount, school, request=None) -> dict:
    """GET /me/ and the sign-in answer: everything the school app needs to draw itself."""
    from apps.academics.services.years import calendar
    from apps.school.models import SetupProgress

    from .services.security import two_step_state

    user = account.user
    enabled = school.enabled_modules
    progress = SetupProgress.objects.filter(pk=1).first()
    launched = bool(progress and progress.launched)
    can_set_up = catalogue.allows(account.permission_map(), "settings", "edit", enabled)
    return {
        "id": str(account.public_id),
        "full_name": user.full_name,
        "display_title": account.display_title,
        "initials": initials(user.full_name),
        "email": user.email,
        "phone": user.phone,
        "phone_display": format_ghana_phone(user.phone) if user.phone else "",
        "role": {
            "key": account.role.key,
            "name": account.role.name,
            "data_scope": account.role.data_scope,
            "kind": account.role.kind,
        },
        "permissions": catalogue.effective(account.permission_map(), enabled),
        "enabled_modules": sorted(enabled),
        "two_step": two_step_state(account),
        "password_changed_at": account.password_changed_at,
        "school": {
            "name": school.name,
            "slug": school.slug,
            "address": school.address,
            "status": school.status,
            "read_only": school.status == "read_only",
        },
        # The banner across the top (09/09): read-only, overdue, renewal coming, trial ending,
        # for those who manage the subscription; "paused" for everyone else when read-only.
        "billing_notice": _notice_for(school, can_set_up),
        # Until a School Admin launches the school (wizard step 6), they're sent to /setup.
        "setup": {"launched": launched, "required": not launched and can_set_up},
        "calendar": calendar(),
        "campuses": _campuses(account),
        # KenteEdu support signed in to look (view only): the banner across the top.
        "support": _support(account, request),
    }


def _support(account, request) -> dict | None:
    if request is None or account.role.key != catalogue.SUPPORT_ROLE:
        return None
    from apps.support import services as support

    return support.info(getattr(request, "_request", request))


def _campuses(account) -> dict | None:
    """Multi-Campus: the switcher's choices, the person's limits and what's chosen now."""
    from apps.campuses import services as campuses
    from apps.campuses.models import Campus

    if not campuses.on() or account.role.kind != "staff" or not Campus.objects.exists():
        return None
    chosen = campuses.chosen_campus(account)
    return {
        "choices": campuses.choices(account),
        "limited": campuses.allowed(account) is not None,
        "current": str(chosen.public_id) if chosen else "",
    }


# --- sign-in --------------------------------------------------------------------------------


class SignInSerializer(serializers.Serializer):
    identifier = serializers.CharField(max_length=200)
    password = serializers.CharField(max_length=256, trim_whitespace=False)
    remember = serializers.BooleanField(default=False)


class TwoStepSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=12)
    method = serializers.ChoiceField(["sms", "totp"], default="sms")
    trust_device = serializers.BooleanField(default=False)


class CodeRequestSerializer(serializers.Serializer):
    phone = serializers.CharField(max_length=30)


class CodeVerifySerializer(serializers.Serializer):
    phone = serializers.CharField(max_length=30)
    code = serializers.CharField(max_length=12)
    remember = serializers.BooleanField(default=False)


class TokenSerializer(serializers.Serializer):
    token = serializers.CharField(max_length=200)


class AcceptInvitationSerializer(serializers.Serializer):
    token = serializers.CharField(max_length=200)
    full_name = serializers.CharField(min_length=2, max_length=150)
    password = serializers.CharField(max_length=256, trim_whitespace=False)
    confirm_password = serializers.CharField(max_length=256, trim_whitespace=False)
    enable_two_step = serializers.BooleanField(default=False)
    accept_terms = serializers.BooleanField(default=False)


class ResetRequestSerializer(serializers.Serializer):
    identifier = serializers.CharField(max_length=200)
    channel = serializers.ChoiceField(["email", "sms"], default="email")


class ResetCompleteSerializer(serializers.Serializer):
    token = serializers.CharField(max_length=200)
    new_password = serializers.CharField(max_length=256, trim_whitespace=False)
    confirm_password = serializers.CharField(max_length=256, trim_whitespace=False)
    sign_out_other_devices = serializers.BooleanField(default=True)


class PasswordCheckSerializer(serializers.Serializer):
    password = serializers.CharField(max_length=256, trim_whitespace=False, allow_blank=True)
    token = serializers.CharField(max_length=200, required=False)


# --- my profile -----------------------------------------------------------------------------


class ProfileSerializer(serializers.Serializer):
    full_name = serializers.CharField(min_length=2, max_length=150, required=False)
    display_title = serializers.CharField(max_length=60, required=False, allow_blank=True)
    email = serializers.EmailField(required=False, allow_blank=True)
    phone = GhanaPhoneField(required=False, allow_blank=True, empty_message="")
    current_password = serializers.CharField(
        required=False, allow_blank=True, trim_whitespace=False
    )

    def validate_email(self, value):
        return value.lower() or None


class ChangePasswordSerializer(serializers.Serializer):
    current_password = serializers.CharField(trim_whitespace=False)
    new_password = serializers.CharField(max_length=256, trim_whitespace=False)
    confirm_password = serializers.CharField(max_length=256, trim_whitespace=False)


class CodeSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=12)


class CurrentPasswordSerializer(serializers.Serializer):
    current_password = serializers.CharField(trim_whitespace=False)


class DeviceSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(source="pk")
    this_device = serializers.SerializerMethodField()
    ip_address = serializers.SerializerMethodField()

    class Meta:
        model = DeviceSession
        fields = [
            "id",
            "label",
            "ip_address",
            "method",
            "created_at",
            "last_seen_at",
            "this_device",
        ]

    def get_this_device(self, device) -> bool:
        return device.pk == self.context.get("current_device")

    def get_ip_address(self, device) -> str:
        from apps.core.ipmask import mask_ip

        return mask_ip(device.ip_address)


# --- Settings → Users -----------------------------------------------------------------------


class UserRowSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="public_id")
    full_name = serializers.CharField(source="user.full_name")
    initials = serializers.SerializerMethodField()
    email = serializers.CharField(source="user.email")
    phone = serializers.CharField(source="user.phone")
    contact = serializers.SerializerMethodField()
    role = serializers.SerializerMethodField()
    two_step = serializers.BooleanField(source="two_step_on")
    status_label = serializers.CharField(source="get_status_display")

    class Meta:
        model = SchoolAccount
        fields = [
            "id",
            "full_name",
            "initials",
            "email",
            "phone",
            "contact",
            "role",
            "last_active_at",
            "two_step",
            "status",
            "status_label",
            "created_at",
            "joined_at",
            "suspended_at",
            "suspension_reason",
        ]

    def get_initials(self, account) -> str:
        return initials(account.user.full_name)

    def get_contact(self, account) -> str:
        """What the list shows under the name: the email, or the phone."""
        user = account.user
        return user.email or (format_ghana_phone(user.phone) if user.phone else "")

    def get_role(self, account) -> dict:
        return {"key": account.role.key, "name": account.role.name}


class InviteSerializer(serializers.Serializer):
    full_name = serializers.CharField(min_length=2, max_length=150)
    identifier = serializers.CharField(max_length=200, help_text="Email or Ghana phone number")
    phone = serializers.CharField(max_length=30, required=False, allow_blank=True)
    role = serializers.SlugRelatedField(slug_field="key", queryset=Role.objects.all())
    send_email = serializers.BooleanField(default=True)
    send_sms = serializers.BooleanField(default=True)
    require_two_step = serializers.BooleanField(default=False)


class InviteRowSerializer(serializers.Serializer):
    full_name = serializers.CharField(min_length=2, max_length=150)
    identifier = serializers.CharField(max_length=200)
    role = serializers.CharField(max_length=40, required=False, allow_blank=True)


class BulkInviteSerializer(serializers.Serializer):
    rows = InviteRowSerializer(many=True, allow_empty=False, max_length=200)
    role = serializers.SlugRelatedField(
        slug_field="key", queryset=Role.objects.all(), help_text="For rows without a role"
    )
    send_email = serializers.BooleanField(default=True)
    send_sms = serializers.BooleanField(default=True)
    require_two_step = serializers.BooleanField(default=False)


class UserUpdateSerializer(serializers.Serializer):
    role = serializers.SlugRelatedField(slug_field="key", queryset=Role.objects.all())


class SuspendSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")


class BulkActionSerializer(serializers.Serializer):
    action = serializers.ChoiceField(
        ["suspend", "reactivate", "reset_password", "resend_invitation"]
    )
    ids = serializers.ListField(child=serializers.UUIDField(), allow_empty=False, max_length=200)


# --- Roles & permissions ---------------------------------------------------------------------


class RoleSerializer(serializers.ModelSerializer):
    users = serializers.IntegerField(read_only=True, default=0)
    module_enabled = serializers.SerializerMethodField()
    data_scope_label = serializers.SerializerMethodField()
    # KenteEdu requires two-step for this role at every school (G4): the switch can't be off.
    two_step_forced = serializers.SerializerMethodField()

    class Meta:
        model = Role
        fields = [
            "key",
            "name",
            "description",
            "data_scope",
            "data_scope_label",
            "kind",
            "module",
            "module_enabled",
            "is_system",
            "is_protected",
            "requires_two_step",
            "two_step_forced",
            "permissions",
            "users",
        ]

    def get_two_step_forced(self, role) -> bool:
        from .platform_rules import two_step_forced

        return two_step_forced(role)

    def get_module_enabled(self, role) -> bool:
        if not role.module:
            return True
        return role.module in self.context.get("enabled_modules", frozenset())

    def get_data_scope_label(self, role) -> str:
        return catalogue.DATA_SCOPES.get(role.data_scope, role.data_scope)


class RoleWriteSerializer(serializers.Serializer):
    name = serializers.CharField(min_length=2, max_length=60)
    description = serializers.CharField(max_length=200, required=False, allow_blank=True)
    data_scope = serializers.ChoiceField(list(catalogue.DATA_SCOPES), required=False)
    kind = serializers.ChoiceField(list(catalogue.KINDS), required=False)
    module = serializers.CharField(max_length=20, required=False, allow_blank=True)
    requires_two_step = serializers.BooleanField(required=False)
    permissions = serializers.DictField(
        child=serializers.ListField(child=serializers.CharField()), required=False
    )
    copy_from = serializers.CharField(max_length=40, required=False, allow_blank=True)

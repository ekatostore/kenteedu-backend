from datetime import timedelta

from django.utils import timezone
from rest_framework import serializers

from apps.core.ghana import REGIONS, format_ghana_phone
from apps.core.serializers import GhanaPhoneField
from apps.onboarding.options import OPTIONAL_MODULE_IDS, OPTIONAL_MODULES, SCHOOL_TYPES

from . import pricing, schema, statuses
from .hosts import RESERVED_SLUGS, SLUG_PATTERN
from .models import DatabaseServer, Plan, ProvisioningRun, School


def slug_problem(slug: str) -> str | None:
    """Why a subdomain can't be used, or None if it's free."""
    if not SLUG_PATTERN.match(slug):
        return "Use 2–40 lowercase letters, numbers and hyphens (not at the start or end)."
    if slug in RESERVED_SLUGS:
        return "That address is reserved. Choose another."
    if School.all_objects.filter(slug=slug).exists():
        return "Another school already uses that address."
    return None


class SubscriptionInputSerializer(serializers.Serializer):
    # Plans switched off, or not offered to new schools (02/07), can't be chosen here.
    plan = serializers.SlugRelatedField(
        slug_field="code", queryset=Plan.objects.filter(is_active=True, available_for_new=True)
    )
    estimated_students = serializers.IntegerField(min_value=1, max_value=20_000)
    starts_on = serializers.DateField(required=False)
    trial_days = serializers.ChoiceField(list(pricing.TRIAL_DAYS), default=14)
    discount = serializers.ChoiceField(list(pricing.DISCOUNTS), default="none")


class AdminInputSerializer(serializers.Serializer):
    full_name = serializers.CharField(min_length=2, max_length=150)
    email = serializers.EmailField()
    phone = GhanaPhoneField(required=False, allow_blank=True, empty_message="")

    def validate_email(self, value: str) -> str:
        return value.lower()


class SchoolCreateSerializer(serializers.Serializer):
    """Screen 04 ("Create a school")."""

    name = serializers.CharField(min_length=2, max_length=150)
    school_type = serializers.ChoiceField(
        [v for v, _ in SCHOOL_TYPES], required=False, allow_blank=True
    )
    region = serializers.ChoiceField(REGIONS, required=False, allow_blank=True)
    city = serializers.CharField(max_length=80, required=False, allow_blank=True)
    official_email = serializers.EmailField()
    phone = GhanaPhoneField(empty_message="Enter the school's phone number.")
    slug = serializers.CharField(max_length=40)
    admin = AdminInputSerializer()
    send_invitation = serializers.BooleanField(default=True)
    subscription = SubscriptionInputSerializer()
    database_server = serializers.SlugRelatedField(
        slug_field="name",
        queryset=DatabaseServer.objects.filter(accepting_new_schools=True),
        required=False,
    )
    seed_defaults = serializers.BooleanField(default=True)
    allowed_modules = serializers.ListField(
        child=serializers.ChoiceField([v for v, _ in OPTIONAL_MODULES]),
        required=False,
        default=list,
    )
    onboarding_request = serializers.UUIDField(required=False, allow_null=True)
    draft = serializers.BooleanField(default=False, help_text="Save without creating it yet.")

    def validate_slug(self, value: str) -> str:
        value = value.strip().lower()
        problem = slug_problem(value)
        if problem:
            raise serializers.ValidationError(problem)
        return value

    def validate_allowed_modules(self, value: list[str]) -> list[str]:
        return [module for module, _ in OPTIONAL_MODULES if module in set(value)]


class SchoolUpdateSerializer(serializers.Serializer):
    name = serializers.CharField(min_length=2, max_length=150, required=False)
    school_type = serializers.ChoiceField(
        [v for v, _ in SCHOOL_TYPES], required=False, allow_blank=True
    )
    region = serializers.ChoiceField(REGIONS, required=False, allow_blank=True)
    city = serializers.CharField(max_length=80, required=False, allow_blank=True)
    official_email = serializers.EmailField(required=False)
    phone = GhanaPhoneField(required=False)
    allowed_modules = serializers.ListField(
        child=serializers.ChoiceField(sorted(OPTIONAL_MODULE_IDS)), required=False
    )


class SuspendSerializer(serializers.Serializer):
    reason = serializers.ChoiceField(["unpaid", "school_requested", "terms_breach", "other"])
    message = serializers.CharField(max_length=300, allow_blank=True, default="")
    until = serializers.DateField(required=False, allow_null=True)
    confirm_slug = serializers.CharField()
    notify = serializers.BooleanField(default=True)

    def validate_until(self, value):
        if value and value <= timezone.localdate():
            raise serializers.ValidationError("Choose a date after today.")
        return value


def _subscription(school: School) -> dict | None:
    subscription = getattr(school, "subscription", None)
    if subscription is None:
        return None
    plan = subscription.plan
    return {
        "plan": plan.code,
        "plan_label": plan.label,
        "price_per_student": plan.price_per_student,
        "per": plan.per,
        "grace_days": plan.grace_days,
        "status": subscription.status,
        "status_label": subscription.get_status_display(),
        "estimated_students": subscription.estimated_students,
        "discount": subscription.discount,
        "starts_on": subscription.starts_on,
        "trial_ends_on": subscription.trial_ends_on,
        "renews_on": subscription.renews_on,
        "first_invoice": pricing.first_invoice(
            plan.terms,
            students=subscription.estimated_students or 1,
            discount=subscription.discount,
            issued_on=subscription.trial_ends_on or subscription.starts_on,
        ),
    }


class SchoolListItemSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="public_id")
    tenant_id = serializers.CharField(source="tenant_code")
    status_label = serializers.SerializerMethodField()
    database_status_label = serializers.CharField(source="get_database_status_display")
    plan = serializers.SerializerMethodField()
    renews = serializers.SerializerMethodField()
    address = serializers.CharField()

    class Meta:
        model = School
        fields = [
            "id",
            "tenant_id",
            "name",
            "slug",
            "address",
            "region",
            "city",
            "status",
            "status_label",
            "database_status",
            "database_status_label",
            "plan",
            "renews",
            "created_at",
        ]

    def get_status_label(self, school) -> str:
        return statuses.label(school.status)

    def get_plan(self, school) -> str | None:
        subscription = getattr(school, "subscription", None)
        return subscription.plan.label if subscription else None

    def get_renews(self, school) -> str | None:
        """'18 Dec 2026', 'Trial ends 7 Dec' or None."""
        subscription = getattr(school, "subscription", None)
        if subscription is None:
            return None
        if subscription.trial_ends_on:
            day = subscription.trial_ends_on
            return f"Trial ends {day.day} {day:%b}"
        if subscription.renews_on:
            day = subscription.renews_on
            return f"{day.day} {day:%b %Y}"
        return None


class SchoolDetailSerializer(SchoolListItemSerializer):
    phone_display = serializers.SerializerMethodField()
    subscription = serializers.SerializerMethodField()
    database = serializers.SerializerMethodField()
    admins = serializers.SerializerMethodField()
    allowed_modules = serializers.ListField()
    suspension = serializers.SerializerMethodField()
    onboarding_request = serializers.SerializerMethodField()

    class Meta(SchoolListItemSerializer.Meta):
        fields = [
            *SchoolListItemSerializer.Meta.fields,
            "school_type",
            "official_email",
            "phone",
            "phone_display",
            "allowed_modules",
            "seed_defaults",
            "subscription",
            "database",
            "admins",
            "suspension",
            "onboarding_request",
            "went_live_at",
        ]

    def get_phone_display(self, school) -> str:
        return format_ghana_phone(school.phone)

    def get_subscription(self, school) -> dict | None:
        return _subscription(school)

    def get_database(self, school) -> dict:
        size = self.context.get("database_size")
        return {
            "name": school.database_name,
            "server": school.database_server.name,
            "server_label": str(school.database_server),
            "status": school.database_status,
            "status_label": school.get_database_status_display(),
            "schema_version": school.schema_version,
            "up_to_date": schema.is_up_to_date(school),
            "migrated_at": school.migrated_at,
            "size_bytes": size,
            "backups": "Render point-in-time recovery (whole server)",
        }

    def get_admins(self, school) -> list[dict]:
        """The first admin from the platform record. Phase 4 lists the school's own admins."""
        return [
            {
                "full_name": school.admin_name,
                "email": school.admin_email,
                "phone": school.admin_phone,
                "role_label": "School Admin",
            }
        ]

    def get_suspension(self, school) -> dict | None:
        if school.status != statuses.SUSPENDED:
            return None
        return {
            "suspended_at": school.suspended_at,
            "until": school.suspended_until,
            "reason": school.suspension_reason,
            "message": school.suspension_message,
        }

    def get_onboarding_request(self, school) -> dict | None:
        request = school.onboarding_request
        if request is None:
            return None
        return {"id": str(request.public_id), "reference": request.reference}


class ProvisioningRunSerializer(serializers.ModelSerializer):
    progress = serializers.SerializerMethodField()
    summary = serializers.SerializerMethodField()

    class Meta:
        model = ProvisioningRun
        fields = [
            "status",
            "progress",
            "steps",
            "log",
            "error",
            "started_at",
            "finished_at",
            "summary",
        ]

    def get_progress(self, run) -> int:
        """Percentage of steps finished (screen 05's progress bar)."""
        steps = run.steps or []
        finished = sum(1 for step in steps if step["status"] in ("done", "skipped"))
        return round(100 * finished / len(steps)) if steps else 0

    def get_summary(self, run) -> dict:
        school = run.school
        subscription = getattr(school, "subscription", None)
        return {
            "sign_in_address": school.address,
            "database": school.database_name,
            "plan": (
                f"{subscription.plan.label}"
                + (
                    f" · trial to {subscription.trial_ends_on:%d %b}"
                    if subscription.trial_ends_on
                    else ""
                )
            )
            if subscription
            else None,
            "admin": school.admin_email,
        }


def default_trial_end(starts_on, trial_days: int):
    return starts_on + timedelta(days=trial_days) if trial_days else None

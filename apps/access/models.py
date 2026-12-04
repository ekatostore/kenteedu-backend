"""School accounts: who can sign in to a school, with which role. Lives in each school's
own database (TENANT_APP_LABELS), next to that school's users and sessions.

A person is a User (apps.accounts, shared) plus a SchoolAccount here: the role, the
account's status, two-step verification and sign-in safety (lockout, sessions).
"""

from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.core.fields import EncryptedTextField
from apps.core.models import BaseModel, TimeStampedModel

from . import permissions as catalogue

LOCKOUT_THRESHOLD = 5
LOCKOUT_MINUTES = 15


class Role(BaseModel):
    """A role on Settings → Roles & permissions. The defaults (apps.access.permissions)
    are created when the school is set up; schools add their own."""

    key = models.SlugField(max_length=40, unique=True)
    name = models.CharField(max_length=60)
    description = models.CharField(max_length=200, blank=True)
    permissions = models.JSONField(default=dict, blank=True)
    data_scope = models.CharField(
        max_length=20, choices=list(catalogue.DATA_SCOPES.items()), default="all"
    )
    kind = models.CharField(max_length=10, default="staff")  # staff, parent or student
    module = models.CharField(max_length=20, blank=True)  # badge: the optional module it's for
    is_system = models.BooleanField(default=False)
    is_protected = models.BooleanField(default=False)
    requires_two_step = models.BooleanField(default=False)
    position = models.PositiveSmallIntegerField(default=100)
    # The modules of permissions.ADDED_LATER this role has been offered (see ensure_defaults).
    offered = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["position", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["name"],
                condition=models.Q(deleted_at__isnull=True),
                name="access_role_unique_live_name",
            )
        ]

    def __str__(self) -> str:
        return self.name

    @classmethod
    def ensure_defaults(cls) -> int:
        """Create any missing default role, and offer existing ones the modules added since
        (permissions.ADDED_LATER); never changes anything else. Returns how many roles were
        created. Run inside use_school_database(...)."""
        created = 0
        for position, default in enumerate(catalogue.DEFAULT_ROLES):
            role, was_created = cls.all_objects.get_or_create(
                key=default.key,
                defaults={
                    "name": default.name,
                    "description": default.description,
                    "permissions": default.permissions,
                    "data_scope": default.data_scope,
                    "kind": default.kind,
                    "module": default.module or "",
                    "is_system": default.is_system,
                    "is_protected": default.is_protected,
                    "requires_two_step": default.requires_two_step,
                    "position": position,
                    "offered": list(catalogue.ADDED_LATER),
                },
            )
            created += was_created
            if not was_created:
                role.offer_new_modules(default)
        return created

    def offer_new_modules(self, default) -> bool:
        """Give a default role the default grant of each module added since it was made."""
        new = [key for key in catalogue.ADDED_LATER if key not in (self.offered or [])]
        if not new:
            return False
        permissions = dict(self.permissions or {})
        for key in new:
            if key in default.permissions and key not in permissions:
                permissions[key] = list(default.permissions[key])
        self.permissions = permissions
        self.offered = [*(self.offered or []), *new]
        self.save(update_fields=["permissions", "offered", "updated_at"])
        return True


class SchoolAccount(BaseModel):
    class Status(models.TextChoices):
        INVITED = "invited", "Invited"
        ACTIVE = "active", "Active"
        SUSPENDED = "suspended", "Suspended"

    class TwoStep(models.TextChoices):
        OFF = "", "Off"
        SMS = "sms", "SMS code"
        AUTHENTICATOR = "totp", "Authenticator app"

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="school_account"
    )
    role = models.ForeignKey(Role, on_delete=models.PROTECT, related_name="accounts")
    # Multi-Campus: limited to these campuses (a campus head, its teachers and office).
    # Empty: the whole school.
    campuses = models.ManyToManyField("campuses.Campus", blank=True, related_name="accounts")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.INVITED)
    display_title = models.CharField(max_length=60, blank=True)  # "Madam Owusu"

    two_step_method = models.CharField(
        max_length=4, choices=TwoStep.choices, default=TwoStep.OFF, blank=True
    )
    two_step_required = models.BooleanField(default=False)  # set on the invitation
    phone_verified_at = models.DateTimeField(null=True, blank=True)
    totp_secret = EncryptedTextField(blank=True, default="")
    totp_confirmed_at = models.DateTimeField(null=True, blank=True)
    totp_last_step = models.BigIntegerField(null=True, blank=True)

    failed_sign_ins = models.PositiveSmallIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    # Copied into the session at sign-in. Bumping it ends every session at once.
    credentials_version = models.PositiveIntegerField(default=1)

    password_changed_at = models.DateTimeField(null=True, blank=True)
    terms_accepted_at = models.DateTimeField(null=True, blank=True)
    last_active_at = models.DateTimeField(null=True, blank=True)
    joined_at = models.DateTimeField(null=True, blank=True)
    suspended_at = models.DateTimeField(null=True, blank=True)
    suspension_reason = models.CharField(max_length=200, blank=True)
    # Per-person tweaks on top of the role (Add staff → "Role & access" checkboxes).
    extra_permissions = models.JSONField(default=dict, blank=True)
    removed_permissions = models.JSONField(default=dict, blank=True)
    invited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["user__full_name"]
        indexes = [
            models.Index(fields=["status", "role"]),
            models.Index(fields=["last_active_at"]),
        ]

    def __str__(self) -> str:
        return f"{self.user} ({self.role.name})"

    @property
    def is_locked(self) -> bool:
        return self.locked_until is not None and self.locked_until > timezone.now()

    @property
    def can_sign_in(self) -> bool:
        return (
            self.status == self.Status.ACTIVE
            and not self.is_deleted
            and self.user.is_active
            and self.user.has_usable_password()
        )

    @property
    def two_step_enforced(self) -> bool:
        """Required by the role ("Required for School Admins"), by the invitation, or by
        KenteEdu for School Admins and Super Admins (G4, apps.access.platform_rules)."""
        from .platform_rules import two_step_forced

        return self.two_step_required or self.role.requires_two_step or two_step_forced(self.role)

    @property
    def authenticator_ready(self) -> bool:
        return bool(self.totp_secret and self.totp_confirmed_at)

    @property
    def two_step_on(self) -> bool:
        if self.two_step_method == self.TwoStep.AUTHENTICATOR:
            return self.authenticator_ready
        return self.two_step_method == self.TwoStep.SMS and bool(self.user.phone)

    def granted_permissions(self) -> dict:
        """The role's permissions with this person's tweaks, whatever their status (what an
        invited person will be able to do once they join)."""
        # System roles always have everything, including modules added in later releases.
        if self.role.is_system:
            return catalogue.full()
        return catalogue.combine(
            self.role.permissions, self.extra_permissions, self.removed_permissions
        )

    def permission_map(self) -> dict:
        """What they may do right now: nothing until they've joined, or while suspended."""
        if self.status != self.Status.ACTIVE:
            return {}
        return self.granted_permissions()


class PasswordHistory(TimeStampedModel):
    """Hashes of recent passwords, for "Not used before"."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="password_history"
    )
    password_hash = models.CharField(max_length=128)

    class Meta:
        ordering = ["-created_at"]


class OneTimeCode(TimeStampedModel):
    """A 6-digit code sent by SMS. Only an HMAC of it is stored."""

    class Purpose(models.TextChoices):
        SIGN_IN = "sign_in", "Sign in"
        TWO_STEP = "two_step", "Two-step verification"
        PASSWORD_RESET = "password_reset", "Password reset"
        VERIFY_PHONE = "verify_phone", "Turn on SMS two-step"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    purpose = models.CharField(max_length=20, choices=Purpose.choices)
    phone = models.CharField(max_length=16)
    code_hash = models.CharField(max_length=64)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["user", "purpose", "created_at"])]


class PasswordResetLink(TimeStampedModel):
    """An emailed reset link, or the step after an SMS reset code. Only the hash is kept."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    token_hash = models.CharField(max_length=64, unique=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)
    requested_by = models.ForeignKey(  # an admin who sent it from Settings → Users
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    def is_usable(self) -> bool:
        return self.used_at is None and self.expires_at > timezone.now()


class TrustedDevice(TimeStampedModel):
    """ "Trust this device for 30 days": skips the two-step code on this browser."""

    DAYS = 30

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="trusted_devices"
    )
    token_hash = models.CharField(max_length=64, unique=True)
    label = models.CharField(max_length=80)
    credentials_version = models.PositiveIntegerField()  # stops working after a password change
    expires_at = models.DateTimeField()
    last_used_at = models.DateTimeField(null=True, blank=True)

    @classmethod
    def expiry(cls):
        return timezone.now() + timedelta(days=cls.DAYS)


class DeviceSession(TimeStampedModel):
    """One signed-in browser or app ("Signed-in devices"). Points at a Django session."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="device_sessions"
    )
    session_key = models.CharField(max_length=40, unique=True)
    label = models.CharField(max_length=80)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    method = models.CharField(max_length=20)  # password, sms_code, invitation, reset
    last_seen_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()

    class Meta:
        ordering = ["-last_seen_at"]

"""Platform staff, their setup links, and platform-wide settings. Platform database only."""

from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.core.fields import EncryptedTextField
from apps.core.models import BaseModel, TimeStampedModel

from . import roles

LOCKOUT_MINUTES = 15
SETUP_LINK_HOURS = 72


class StaffAccount(BaseModel):
    """A person who works on the platform (not a school user)."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="staff_account"
    )
    role = models.CharField(max_length=20, choices=roles.ROLE_CHOICES)
    is_active = models.BooleanField(default=True)

    # Authenticator app (TOTP). The secret is encrypted at rest.
    totp_secret = EncryptedTextField(blank=True, default="")
    totp_confirmed_at = models.DateTimeField(null=True, blank=True)
    totp_last_step = models.BigIntegerField(null=True, blank=True)

    failed_sign_ins = models.PositiveSmallIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    # Copied into the session at sign-in. Bumping it ends every session at once.
    credentials_version = models.PositiveIntegerField(default=1)

    last_seen_at = models.DateTimeField(null=True, blank=True)
    # For "3 new requests since you last looked".
    requests_seen_at = models.DateTimeField(null=True, blank=True)
    invited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )

    class Meta:
        ordering = ["user__full_name"]
        indexes = [models.Index(fields=["role", "is_active"])]

    def __str__(self) -> str:
        return f"{self.user} ({self.role_label})"

    @property
    def role_label(self) -> str:
        return roles.role_label(self.role)

    @property
    def permissions(self) -> frozenset[str]:
        return roles.permissions_for(self.role) if self.is_active else frozenset()

    def has_permission(self, permission: str) -> bool:
        return permission in self.permissions

    @property
    def two_step_enabled(self) -> bool:
        return bool(self.totp_secret and self.totp_confirmed_at)

    def is_locked(self, now=None) -> bool:
        return self.locked_until is not None and self.locked_until > (now or timezone.now())

    @property
    def can_sign_in(self) -> bool:
        return (
            self.is_active and not self.is_deleted and self.user.is_active and self.two_step_enabled
        )


def default_setup_expiry():
    return timezone.now() + timedelta(hours=SETUP_LINK_HOURS)


class StaffSetupLink(BaseModel):
    """An emailed one-time link: join the team (invite) or set up 2-step again (reset)."""

    class Purpose(models.TextChoices):
        INVITE = "invite", "Invitation"
        RESET_TWO_STEP = "reset_two_step", "2-step reset"

    purpose = models.CharField(max_length=20, choices=Purpose.choices)
    email = models.EmailField()
    full_name = models.CharField(max_length=150, blank=True)
    role = models.CharField(max_length=20, choices=roles.ROLE_CHOICES, blank=True)
    # For resets: whose 2-step is being set up again.
    account = models.ForeignKey(
        StaffAccount, null=True, blank=True, on_delete=models.CASCADE, related_name="setup_links"
    )
    token_hash = models.CharField(max_length=64, unique=True)
    # Generated when the link is first opened, confirmed with a code when it's completed.
    pending_totp_secret = EncryptedTextField(blank=True, default="")
    expires_at = models.DateTimeField(default=default_setup_expiry)
    used_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["email", "purpose"])]

    def __str__(self) -> str:
        return f"{self.get_purpose_display()} for {self.email}"

    def is_usable(self, now=None) -> bool:
        now = now or timezone.now()
        return self.used_at is None and self.revoked_at is None and self.expires_at > now


class PlatformSettings(TimeStampedModel):
    """Screen 18. One row (id 1). Secrets and providers stay in environment variables."""

    company_name = models.CharField(max_length=150, blank=True)
    company_tin = models.CharField("TIN", max_length=30, blank=True)
    support_phone = models.CharField(max_length=30, blank=True)
    support_email = models.EmailField(blank=True)
    # "Also email" on screen 13: shared inboxes that hear about every join request.
    onboarding_alert_emails = models.JSONField(default=list, blank=True)
    custom_domains_enabled = models.BooleanField(default=False)
    support_sign_in_requires_school_approval = models.BooleanField(default=True)
    support_sign_in_super_admin_only = models.BooleanField(default=False)
    require_two_step_for_school_admins = models.BooleanField(default=True)
    lockout_threshold = models.PositiveSmallIntegerField(default=5)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )

    class Meta:
        verbose_name = "platform settings"
        verbose_name_plural = "platform settings"

    def __str__(self) -> str:
        return "Platform settings"

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Platform settings can't be deleted.")

    @classmethod
    def load(cls) -> "PlatformSettings":
        """The settings row, created from environment defaults the first time."""
        instance, _ = cls.objects.get_or_create(
            pk=1,
            defaults={
                "company_name": settings.PRODUCT_NAME,
                "support_phone": settings.SUPPORT_PHONE,
                "support_email": settings.SUPPORT_EMAIL,
                "onboarding_alert_emails": list(settings.ONBOARDING_ALERT_EMAILS),
            },
        )
        return instance

"""People who sign in.

Defined now because Django's user model can't be swapped after the first migration. The
same table exists in the platform database (platform staff) and in every school database
(that school's admins, teachers, parents and students; see apps.access). People sign in
with an email address or a Ghana phone number; there are no usernames.
"""

from django.contrib.auth.models import AbstractBaseUser, BaseUserManager, PermissionsMixin
from django.db import models
from django.utils import timezone

from apps.core.ghana import to_e164_ghana_phone


class UserManager(BaseUserManager):
    use_in_migrations = True

    def _create_user(self, email: str | None, password: str | None, **extra_fields):
        email = self.normalize_email(email).lower() if email else None
        if not email and not extra_fields.get("phone"):
            raise ValueError("An email address or a phone number is required.")
        user = self.model(email=email, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(self, email: str | None, password: str | None = None, **extra_fields):
        extra_fields.setdefault("is_staff", False)
        extra_fields.setdefault("is_superuser", False)
        return self._create_user(email, password, **extra_fields)

    def create_superuser(self, email: str, password: str | None = None, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        if extra_fields.get("is_staff") is not True or extra_fields.get("is_superuser") is not True:
            raise ValueError("A superuser needs is_staff=True and is_superuser=True.")
        if not email:
            raise ValueError("A superuser needs an email address.")
        return self._create_user(email, password, **extra_fields)


class User(AbstractBaseUser, PermissionsMixin):
    # Optional in school databases: parents, students and drivers may only have a phone.
    # Platform staff always have one. Unique when set (NULL never clashes).
    email = models.EmailField("email address", unique=True, null=True, blank=True)
    full_name = models.CharField(max_length=150)
    # E.164, e.g. +233248135520. Optional, but unique when set (sign-in by phone, Phase 4).
    phone = models.CharField(max_length=16, unique=True, null=True, blank=True)

    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(
        default=False, help_text="Can sign in to the platform admin site."
    )
    date_joined = models.DateTimeField(default=timezone.now)

    objects = UserManager()

    USERNAME_FIELD = "email"
    EMAIL_FIELD = "email"
    REQUIRED_FIELDS = ["full_name"]

    class Meta:
        ordering = ["full_name"]

    def __str__(self) -> str:
        return self.full_name or self.email or self.phone or ""

    def clean(self) -> None:
        super().clean()
        self.email = (
            self.__class__.objects.normalize_email(self.email).lower() if self.email else None
        )
        if self.phone:
            self.phone = to_e164_ghana_phone(self.phone) or self.phone
        else:
            self.phone = None

    def delete(self, *args, **kwargs):
        """People are deactivated (is_active=False), never deleted: their name stays on audit
        events, and the same table lives in several databases, so a cascade from one
        database can't safely reach tables that only exist in another."""
        raise ValueError("Users can't be deleted. Set is_active=False instead.")

    def get_full_name(self) -> str:
        return self.full_name

    def get_short_name(self) -> str:
        return self.full_name.split(" ")[0] if self.full_name else (self.email or "")

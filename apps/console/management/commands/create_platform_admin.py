"""Create the first Platform Super Admin, with their authenticator, from the command line.

python manage.py create_platform_admin
"""

import getpass

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.audit.services import record_event
from apps.console import roles, totp
from apps.console.models import StaffAccount

User = get_user_model()


class Command(BaseCommand):
    help = "Create a Platform Super Admin and connect their authenticator app."

    def add_arguments(self, parser):
        parser.add_argument("--email")
        parser.add_argument("--name")

    def handle(self, *args, **options):
        email = (options["email"] or input("Work email: ")).strip().lower()
        name = (options["name"] or input("Full name: ")).strip()
        if not email or not name:
            raise CommandError("Email and name are required.")
        if StaffAccount.objects.filter(user__email__iexact=email).exists():
            raise CommandError("That person is already on the platform team.")

        user = User.objects.filter(email__iexact=email).first() or User(email=email)
        user.full_name = name
        password = getpass.getpass("Password: ")
        if password != getpass.getpass("Password (again): "):
            raise CommandError("The passwords don't match.")
        try:
            validate_password(password, user=user)
        except ValidationError as error:
            raise CommandError(" ".join(error.messages)) from error

        secret = totp.new_secret()
        link = totp.provisioning_uri(secret, account=email, issuer=settings.PRODUCT_NAME)
        self.stdout.write(
            "\nAdd this account to your authenticator app.\n"
            "Scan the link as a QR code (any QR generator), or type the key in by hand:\n\n"
            f"  Link: {link}\n"
            f"  Key:  {secret}\n"
        )
        for _attempt in range(3):
            step = totp.verify(secret, input("6-digit code from the app: "))
            if step is not None:
                break
            self.stdout.write(self.style.WARNING("That code isn't right. Try again."))
        else:
            raise CommandError("Couldn't confirm the authenticator. Nothing was created.")

        with transaction.atomic():
            user.set_password(password)
            user.is_staff = True  # can also use the Django admin
            user.is_superuser = True
            user.save()
            account = StaffAccount.objects.create(
                user=user,
                role=roles.SUPER_ADMIN,
                totp_secret=secret,
                totp_confirmed_at=timezone.now(),
                totp_last_step=step,
            )
            record_event(
                "staff.joined",
                actor_label="Command line",
                target=account,
                summary=f"{name} created as Platform Super Admin",
            )
        self.stdout.write(self.style.SUCCESS(f"\n{name} can now sign in to the console."))

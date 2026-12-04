"""python manage.py unlock_staff <email> — clear a lockout after failed sign-ins."""

from django.core.management.base import BaseCommand, CommandError

from apps.console.models import StaffAccount
from apps.console.services.team import unlock


class Command(BaseCommand):
    help = "Clear a sign-in lockout."

    def add_arguments(self, parser):
        parser.add_argument("email")

    def handle(self, *args, email: str, **options):
        account = (
            StaffAccount.objects.select_related("user")
            .filter(user__email__iexact=email.strip())
            .first()
        )
        if account is None:
            raise CommandError("No platform team member has that email.")
        unlock(account, by=None)
        self.stdout.write(self.style.SUCCESS(f"{account.user.full_name} can sign in again."))

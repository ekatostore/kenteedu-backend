"""Lost phone and no Super Admin to help: python manage.py reset_staff_two_step <email>"""

from django.core.management.base import BaseCommand, CommandError

from apps.console.models import StaffAccount
from apps.console.services.setup import reset_two_step


class Command(BaseCommand):
    help = "Turn off someone's authenticator, sign them out, and print a setup link."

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
        url = reset_two_step(account, by=None)
        self.stdout.write(
            self.style.SUCCESS(f"Done. The link was emailed to {account.user.email}. It is also:")
        )
        self.stdout.write(url)

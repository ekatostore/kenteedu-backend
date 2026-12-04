"""Check the email setup: python manage.py send_test_email you@example.com"""

from django.conf import settings
from django.core.mail import send_mail
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.messaging.services import email_backend_name


class Command(BaseCommand):
    help = "Send a test email through the configured email backend (Resend in production)."

    def add_arguments(self, parser):
        parser.add_argument("email")

    def handle(self, *args, email: str, **options):
        stamp = timezone.localtime().strftime("%Y-%m-%d %H:%M:%S")
        try:
            send_mail(
                subject=f"{settings.PRODUCT_NAME} test email",
                message=f"This test email was sent at {stamp}. Email is working.",
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[email],
            )
        except Exception as error:
            raise CommandError(f"Not sent: {error!r}") from error
        self.stdout.write(self.style.SUCCESS(f"Sent to {email} via {email_backend_name()}."))

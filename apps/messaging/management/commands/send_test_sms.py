"""Check the SMS setup: python manage.py send_test_sms 0241234567"""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.core.ghana import to_e164_ghana_phone
from apps.messaging.errors import SendError
from apps.messaging.services import send_sms


class Command(BaseCommand):
    help = "Send a test SMS through the configured SMS backend (Arkesel in production)."

    def add_arguments(self, parser):
        parser.add_argument("phone", help="A Ghana phone number, e.g. 024 123 4567")

    def handle(self, *args, phone: str, **options):
        number = to_e164_ghana_phone(phone)
        if number is None:
            raise CommandError("That isn't a Ghana phone number.")
        stamp = timezone.localtime().strftime("%H:%M:%S")
        try:
            outcome = send_sms(
                to=[number],
                message=f"{settings.PRODUCT_NAME}: test SMS sent at {stamp}. SMS is working.",
                purpose="test",
                idempotency_key=f"test-sms:{number}:{timezone.now().isoformat()}",
            )
        except SendError as error:
            raise CommandError(f"Not sent: {error}") from error
        self.stdout.write(
            self.style.SUCCESS(
                f"Sent to {number} via {outcome.log.provider} ({settings.SMS_BACKEND})."
            )
        )

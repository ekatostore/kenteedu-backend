"""Make the key pair for phone notifications (Web Push). Run it once, then set
WEB_PUSH_PRIVATE_KEY on Render (web service and worker) and in your password manager.

    python manage.py generate_push_keys

Never replace the key once people use push: every phone would have to turn it on again.
"""

from django.conf import settings
from django.core.management.base import BaseCommand

from apps.communication.services import push


class Command(BaseCommand):
    help = "Print a new Web Push (VAPID) private key, and its public key."

    def handle(self, *args, **options):
        if settings.WEB_PUSH_PRIVATE_KEY:
            self.stdout.write(
                self.style.WARNING(
                    "WEB_PUSH_PRIVATE_KEY is already set. Only replace it if push isn't used yet."
                )
            )
        private = push.generate_private_key()
        _, public = push._keys(private)
        self.stdout.write("WEB_PUSH_PRIVATE_KEY=" + private)
        self.stdout.write("")
        self.stdout.write("Public key (the app fetches it; shown here only to check): " + public)

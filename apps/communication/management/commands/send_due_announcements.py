from django.core.management.base import BaseCommand

from apps.communication.tasks import send_due_announcements


class Command(BaseCommand):
    help = "Send the scheduled announcements that are due, for every school."

    def handle(self, *args, **options):
        sent = send_due_announcements()
        self.stdout.write(self.style.SUCCESS(f"Queued {sent} announcement(s)."))

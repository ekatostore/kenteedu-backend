"""Restore a backup into a scratch database, check it, drop it:
python manage.py backup_drill (the least recently checked), or --school northbridge."""

from django.core.management.base import BaseCommand, CommandError

from apps.backups import jobs
from apps.tenancy.models import School


class Command(BaseCommand):
    help = "Check that a backup really restores (into a scratch database that's then dropped)."

    def add_arguments(self, parser):
        group = parser.add_mutually_exclusive_group()
        group.add_argument("--school", help="The school's subdomain (its latest backup)")
        group.add_argument("--platform", action="store_true")

    def handle(self, *args, school=None, platform=False, **options):
        backup = None
        if school or platform:
            target = None
            if school:
                target = School.objects.filter(slug=school).first()
                if target is None:
                    raise CommandError(f"No school with the subdomain {school!r}.")
            backup = jobs.latest(target)
            if backup is None:
                raise CommandError("There's no successful backup to check.")
        drill = jobs.drill(backup)
        if drill is None:
            raise CommandError("There are no backups yet.")
        self.stdout.write(drill.log)
        if drill.status != "succeeded":
            raise CommandError(f"The drill failed: {drill.error}")
        self.stdout.write(self.style.SUCCESS("The backup restores and checks out."))

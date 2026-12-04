"""Back up now, without the console: python manage.py backup_now --school northbridge
(or --platform, or --all). Runs here, in this window, and waits."""

from django.core.management.base import BaseCommand, CommandError

from apps.backups import jobs
from apps.backups.models import Backup
from apps.tenancy.models import School


class Command(BaseCommand):
    help = "Back up one school's database, the platform database, or all of them."

    def add_arguments(self, parser):
        group = parser.add_mutually_exclusive_group(required=True)
        group.add_argument("--school", help="The school's subdomain")
        group.add_argument("--platform", action="store_true")
        group.add_argument("--all", action="store_true")

    def handle(self, *args, school=None, platform=False, all=False, **options):
        if school:
            found = School.objects.select_related("database_server").filter(slug=school).first()
            if found is None:
                raise CommandError(f"No school with the subdomain {school!r}.")
            targets = [found]
        elif platform:
            targets = [None]
        else:
            targets = [None, *jobs.schools_to_back_up()]
        failed = 0
        for target in targets:
            label = target.slug if target else "platform"
            try:
                backup = jobs.backup_now(school=target, kind=Backup.Kind.MANUAL)
            except Exception as error:
                failed += 1
                self.stderr.write(self.style.ERROR(f"{label}: {error}"))
                continue
            if backup.status == Backup.Status.SUCCEEDED:
                self.stdout.write(
                    self.style.SUCCESS(
                        f"{label}: {backup.tables} tables, {backup.rows} rows → {backup.key}"
                    )
                )
            else:
                failed += 1
                self.stderr.write(self.style.ERROR(f"{label}: {backup.error}"))
        if failed:
            raise CommandError(f"{failed} backup(s) failed.")

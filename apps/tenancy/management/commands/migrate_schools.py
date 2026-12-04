"""Bring every school database up to date. Runs on every deploy (after `migrate`):

    python manage.py migrate && python manage.py migrate_schools

Carries on past a failing school (it's marked "migration failed" and isn't served until
Retry succeeds in the console). --strict makes the command fail if any school failed.
"""

from django.core.management.base import BaseCommand, CommandError

from apps.tenancy import rollouts


class Command(BaseCommand):
    help = "Migrate every school database."

    def add_arguments(self, parser):
        parser.add_argument("--strict", action="store_true", help="Exit with an error if any fail.")

    def handle(self, *args, strict: bool = False, **options):
        rollout = rollouts.start(label="Deploy")
        total = rollout.results.count()
        if not total:
            rollouts.finish(rollout)
            self.stdout.write("No school databases to migrate.")
            return
        self.stdout.write(f"Migrating {total} school database(s) to {rollout.release}...")
        for result in rollout.results.select_related("school"):
            outcome = rollouts.migrate_one(result)
            self.stdout.write(f"  {result.school.database_name}: {outcome.get_status_display()}")
        rollouts.finish(rollout)
        counts = rollouts.summary(rollout)
        message = (
            f"{counts['succeeded']} migrated, {counts['skipped']} up to date, "
            f"{counts['failed']} failed."
        )
        if counts["failed"] and strict:
            raise CommandError(message)
        style = self.style.WARNING if counts["failed"] else self.style.SUCCESS
        self.stdout.write(style(message))

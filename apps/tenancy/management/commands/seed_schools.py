"""Run the default-data seeders on existing school databases. Seeders only add what's
missing, so this is safe to run any time (and after migrate_schools on each deploy).

    python manage.py seed_schools            # every live school
    python manage.py seed_schools northbridge
"""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand

from apps.school.seed import SEEDERS
from apps.tenancy import databases, rollouts
from apps.tenancy.context import use_school_database


class Command(BaseCommand):
    help = "Add missing default data (roles...) to school databases."

    def add_arguments(self, parser):
        parser.add_argument("slugs", nargs="*", help="Only these schools (subdomains).")

    def handle(self, *args, slugs: list[str], **options):
        schools = rollouts.migratable_schools()
        if slugs:
            schools = schools.filter(slug__in=slugs)
        count = 0
        for school in schools:
            alias = databases.register(school)
            with use_school_database(alias):
                for seeder in SEEDERS:
                    self.stdout.write(f"  {school.slug}: {seeder.run(school, alias)}")
                self._admin_account(school)
            count += 1
        self.stdout.write(self.style.SUCCESS(f"Seeded {count} school(s)."))

    def _admin_account(self, school) -> None:
        """Schools set up before accounts existed: give the first admin an account."""
        from apps.access.models import Role, SchoolAccount

        user = get_user_model().objects.filter(email__iexact=school.admin_email).first()
        if user is None:
            return
        _, created = SchoolAccount.objects.get_or_create(
            user=user,
            defaults={
                "role": Role.objects.get(key="school_admin"),
                "status": SchoolAccount.Status.ACTIVE
                if user.has_usable_password()
                else SchoolAccount.Status.INVITED,
            },
        )
        if created:
            self.stdout.write(f"  {school.slug}: account for {user.email} created")

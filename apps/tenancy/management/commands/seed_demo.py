"""Make a demo school, ready to show: python manage.py seed_demo

    python manage.py seed_demo                       # "Akwaaba Demo Academy" at akwaaba-demo
    python manage.py seed_demo --slug demo2 --students 150 --password "Demo#2026pass"

Creates the school (its own database, like the console does), then fills it with made-up
classes, staff, students, families, timetables, registers, scores, fees, payments, events
and announcements (apps.school.demo). Nobody is invited and nothing is sent: the demo's phone
numbers and @example.com addresses never reach Arkesel or Resend. Prints the sign-ins.
"""

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.tenancy import provisioning, statuses
from apps.tenancy.console_serializers import default_trial_end, slug_problem
from apps.tenancy.models import DatabaseServer, Plan, School, Subscription
from apps.tenancy.naming import database_name_for
from apps.tenancy.scope import school_scope

# On your own computer (DEBUG) the demo's password is this well-known one. Anywhere else a
# random one is made and printed once, unless --password is given: a published password on a
# live address would let anyone into the demo school's admin account.
LOCAL_PASSWORD = "Akwaaba#Demo2026"  # noqa: S105


def _new_password() -> str:
    import secrets

    return f"Demo-{secrets.token_urlsafe(9)}#{secrets.randbelow(90) + 10}"


def _drop_placeholder_admin(school) -> None:
    """Setting up made an invited admin for school.admin_email; the demo has its own."""
    from apps.access.models import SchoolAccount

    SchoolAccount.objects.filter(user__email=school.admin_email, status="invited").delete()


class Command(BaseCommand):
    help = "Create a demo school full of made-up (never contacted) people and data."

    def add_arguments(self, parser):
        parser.add_argument("--slug", default="akwaaba-demo", help="Its subdomain.")
        parser.add_argument("--name", default="Akwaaba Demo Academy")
        parser.add_argument("--students", type=int, default=420)
        parser.add_argument(
            "--password",
            default="",
            help="For every demo sign-in (default: a random one, printed at the end).",
        )
        parser.add_argument("--seed", type=int, default=2026, help="Same seed, same school.")

    def handle(self, *args, slug, name, students, password, seed, **options):
        from apps.messaging.demo import DEMO_EMAIL_DOMAIN, DEMO_PHONE_PREFIX
        from apps.school import demo

        if School.objects.filter(slug=slug).exists():
            raise CommandError(
                f"There's already a school at {slug}. Choose another --slug (or archive and "
                "delete that one from the console first)."
            )
        problem = slug_problem(slug)
        if problem:
            raise CommandError(problem)
        if not 10 <= students <= 3000:
            raise CommandError("Give between 10 and 3000 students.")
        from django.conf import settings

        password = password or (LOCAL_PASSWORD if settings.DEBUG else _new_password())
        if len(password) < 10:
            raise CommandError("Use a password of 10 characters or more.")

        provisioning.ensure_plans()
        with transaction.atomic():
            school = School.objects.create(
                name=name,
                slug=slug,
                school_type="basic",
                region="Greater Accra",
                city="Accra",
                official_email=f"office@{DEMO_EMAIL_DOMAIN}",
                phone=f"{DEMO_PHONE_PREFIX}9999",
                admin_name="Demo Head of School",
                admin_email=f"setup.{slug}@{DEMO_EMAIL_DOMAIN}",
                send_invitation=False,
                seed_defaults=True,
                database_name=database_name_for(slug),
                database_server=DatabaseServer.default(),
                allowed_modules=["fees", "messaging", "library", "transport"],
                status=statuses.DRAFT,
            )
            today = timezone.localdate()
            Subscription.objects.create(
                school=school,
                plan=Plan.objects.get(code="term"),
                status=Subscription.Status.TRIAL,
                estimated_students=students,
                starts_on=today,
                trial_ends_on=default_trial_end(today, 30),
            )
        self.stdout.write(f"Setting up {name} at {school.address}…")
        run = provisioning.run(provisioning.new_run(school).pk)
        if run.status != run.Status.SUCCEEDED:
            raise CommandError(f"Setting up the school failed: {run.error}")

        self.stdout.write(f"Filling it with {students} students and their school…")
        with school_scope(school.pk) as found:
            built = demo.build(found, students=students, password=password, seed=seed)
            _drop_placeholder_admin(found)
        School.objects.filter(pk=school.pk).update(
            admin_name="Demo Head of School", admin_email=built.admin_email
        )

        self.stdout.write(self.style.SUCCESS(f"\n{name} is ready at {school.address}"))
        for key, value in built.counts.items():
            self.stdout.write(f"  {key}: {value}")
        self.stdout.write(f"\nSign in with any of these. Password for all: {password}")
        self.stdout.write("(Keep it somewhere safe: it isn't shown again.)")
        for who, email in built.logins:
            self.stdout.write(f"  {who:<32} {email}")
        self.stdout.write(
            "\nThe demo's phone numbers and @example.com addresses never receive SMS or email."
        )

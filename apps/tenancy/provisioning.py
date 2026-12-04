"""Setting a school up, step by step (screen 05). Every step is safe to repeat, so a failed
run is retried from the step that failed."""

import logging
import traceback
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from apps.audit.services import SYSTEM, record_event
from apps.core.tokens import hash_token, new_token
from apps.school.models import SchoolInvitation
from apps.school.seed import SEEDERS

from . import databases, schema, statuses
from .context import use_school_database
from .models import Plan, ProvisioningRun, School, Subscription

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Step:
    key: str
    label: str


STEPS = (
    Step("database", "Database created"),
    Step("migrations", "Running migrations"),
    Step("seed", "Seeding defaults"),
    Step("subscription", "Creating subscription"),
    Step("admin", "Creating admin account"),
    Step("invitation", "Sending invitation"),
)


class ProvisioningError(Exception):
    pass


def new_run(school: School, *, by=None) -> ProvisioningRun:
    """A run that resumes from where the last one stopped (finished steps stay done)."""
    previous = school.provisioning_runs.first()
    done = {
        step["key"]
        for step in (previous.steps if previous else [])
        if step["status"] in ("done", "skipped")
    }
    steps = [
        {
            "key": step.key,
            "label": step.label,
            "status": "done" if step.key in done else "pending",
            "detail": "",
            "started_at": None,
            "finished_at": None,
        }
        for step in STEPS
    ]
    return ProvisioningRun.objects.create(school=school, steps=steps, started_by=by)


class _Recorder:
    """Writes progress to the run row as it happens, so screen 05 can poll it."""

    def __init__(self, run: ProvisioningRun):
        self.run = run

    def log(self, line: str) -> None:
        stamp = timezone.localtime().strftime("%H:%M:%S")
        self.run.log += f"{stamp}  {line}\n"
        ProvisioningRun.objects.filter(pk=self.run.pk).update(
            log=self.run.log, updated_at=timezone.now()
        )

    def step(self, key: str, status: str, detail: str = "") -> None:
        now = timezone.now().isoformat()
        for step in self.run.steps:
            if step["key"] == key:
                step["status"] = status
                if detail:
                    step["detail"] = detail
                if status == "running":
                    step["started_at"] = now
                elif status in ("done", "failed", "skipped"):
                    step["finished_at"] = now
        ProvisioningRun.objects.filter(pk=self.run.pk).update(
            steps=self.run.steps, updated_at=timezone.now()
        )


# --- the steps -------------------------------------------------------------------------------


def _database(school: School, rec: _Recorder) -> str:
    created = databases.create_database(school)
    rec.log(f"create database {school.database_name} ... {'ok' if created else 'exists'}")
    return f"{school.database_name} on {school.database_server}"


def _migrations(school: School, rec: _Recorder) -> str:
    School.objects.filter(pk=school.pk).update(database_status=statuses.DB_MIGRATING)
    output = databases.migrate(school, log=rec.log)
    applied = sum(1 for line in output.splitlines() if line.strip().startswith("Applying"))
    School.objects.filter(pk=school.pk).update(
        database_status=statuses.DB_HEALTHY,
        schema_version=schema.current_release(),
        schema_fingerprint=schema.current_fingerprint(),
        migrated_at=timezone.now(),
    )
    return f"{applied} applied · {schema.current_release()}"


def _seed(school: School, rec: _Recorder) -> str:
    if not school.seed_defaults:
        return "skipped (not requested)"
    alias = databases.register(school)
    done = []
    with use_school_database(alias):
        for seeder in SEEDERS:
            result = seeder.run(school, alias)
            rec.log(f"seed {seeder.key} ... {result}")
            done.append(seeder.label)
    return ", ".join(done)


def _subscription(school: School, rec: _Recorder) -> str:
    subscription = Subscription.objects.filter(school=school).select_related("plan").first()
    if subscription is None:
        raise ProvisioningError("The school has no subscription settings.")
    rec.log(f"subscription {subscription.plan.code} ... {subscription.get_status_display()}")
    if subscription.trial_ends_on:
        return f"{subscription.plan.label} · trial to {subscription.trial_ends_on:%d %b}"
    return subscription.plan.label


def _admin(school: School, rec: _Recorder) -> str:
    """The first School Admin: a user without a password and an "invited" account."""
    from apps.access.models import Role, SchoolAccount

    alias = databases.register(school)
    User = get_user_model()
    with use_school_database(alias):
        Role.ensure_defaults()
        user = User.objects.filter(email__iexact=school.admin_email).first()
        if user is None:
            user = User.objects.create_user(
                school.admin_email.lower(),
                password=None,  # set when they accept the invitation
                full_name=school.admin_name,
                phone=school.admin_phone or None,
            )
            rec.log(f"admin {user.email} ... created")
        else:
            rec.log(f"admin {user.email} ... exists")
        SchoolAccount.objects.get_or_create(
            user=user,
            defaults={
                "role": Role.objects.get(key="school_admin"),
                "status": SchoolAccount.Status.INVITED,
            },
        )
    return school.admin_name


def _invitation(school: School, rec: _Recorder) -> str:
    if not school.send_invitation:
        return "skipped (not requested)"
    alias = databases.register(school)
    token = new_token()
    from apps.access.models import SchoolAccount

    with use_school_database(alias), transaction.atomic(using=alias):
        account = SchoolAccount.objects.filter(user__email__iexact=school.admin_email).first()
        SchoolInvitation.objects.filter(
            email__iexact=school.admin_email, accepted_at__isnull=True, revoked_at__isnull=True
        ).update(revoked_at=timezone.now())
        invitation = SchoolInvitation.objects.create(
            email=school.admin_email.lower(),
            full_name=school.admin_name,
            phone=school.admin_phone,
            role="school_admin",
            account=account,
            channels=["email", "sms"] if school.admin_phone else ["email"],
            token_hash=hash_token(token),
        )
    url = (
        settings.SCHOOL_URL_TEMPLATE.format(slug=school.slug) + f"/accept-invitation?token={token}"
    )
    from .tasks import send_admin_invitation

    send_admin_invitation.delay(school.pk, invitation.pk, url)
    channels = "email and SMS" if school.admin_phone else "email"
    rec.log(f"invitation {school.admin_email} ... queued ({channels})")
    return channels.capitalize()


RUNNERS = {
    "database": _database,
    "migrations": _migrations,
    "seed": _seed,
    "subscription": _subscription,
    "admin": _admin,
    "invitation": _invitation,
}


def run(run_id: int) -> ProvisioningRun:
    """Do every step that isn't done yet. Called by the provision_school job."""
    provisioning = ProvisioningRun.objects.select_related("school__database_server").get(pk=run_id)
    school = provisioning.school
    rec = _Recorder(provisioning)
    provisioning.status = ProvisioningRun.Status.RUNNING
    provisioning.started_at = timezone.now()
    provisioning.error = ""
    provisioning.save(update_fields=["status", "started_at", "error", "updated_at"])
    School.objects.filter(pk=school.pk).update(status=statuses.PROVISIONING)

    for step in provisioning.steps:
        if step["status"] in ("done", "skipped"):
            continue
        rec.step(step["key"], "running")
        try:
            detail = RUNNERS[step["key"]](school, rec)
        except Exception as error:
            logger.exception("Provisioning %s failed at %s", school.slug, step["key"])
            rec.step(step["key"], "failed", str(error)[:300])
            rec.log(f"{step['key']} ... FAILED: {error}")
            provisioning.status = ProvisioningRun.Status.FAILED
            provisioning.error = "".join(traceback.format_exception_only(type(error), error))[:4000]
            provisioning.finished_at = timezone.now()
            provisioning.save(update_fields=["status", "error", "finished_at", "updated_at"])
            School.objects.filter(pk=school.pk).update(status=statuses.FAILED)
            record_event(
                "school.provisioning_failed",
                actor_label=SYSTEM,
                target=school,
                summary=f"Setup failed at “{step['label']}”: {str(error)[:150]}",
            )
            _notify_failure(school, step["label"], error)
            return provisioning
        status = "skipped" if detail.startswith("skipped") else "done"
        rec.step(step["key"], status, detail)

    _finish(school, provisioning)
    return provisioning


def _finish(school: School, provisioning: ProvisioningRun) -> None:
    now = timezone.now()
    subscription = getattr(school, "subscription", None)
    live_status = statuses.TRIAL if subscription and subscription.trial_ends_on else statuses.ACTIVE
    School.objects.filter(pk=school.pk).update(status=live_status, went_live_at=now)
    school.refresh_from_db()
    school.save(update_fields=["updated_at"])  # clears the lookup cache
    provisioning.status = ProvisioningRun.Status.SUCCEEDED
    provisioning.finished_at = now
    provisioning.save(update_fields=["status", "finished_at", "updated_at"])
    seconds = int((now - (provisioning.started_at or now)).total_seconds())
    record_event(
        "school.provisioned",
        actor=provisioning.started_by,
        actor_label="" if provisioning.started_by else SYSTEM,
        target=school,
        summary=f"Database {school.database_name} provisioned in {seconds} s",
    )
    if school.onboarding_request_id:
        _mark_request_created(school)


def _mark_request_created(school: School) -> None:
    from apps.onboarding import stages
    from apps.onboarding.models import OnboardingRequest

    with transaction.atomic():
        request = OnboardingRequest.objects.select_for_update().get(pk=school.onboarding_request_id)
        if stages.can_move(request.status, stages.SCHOOL_CREATED, by_system=True):
            request.status = stages.SCHOOL_CREATED
            request.school_created_at = timezone.now()
            request.save(update_fields=["status", "school_created_at", "updated_at"])
            record_event(
                "onboarding_request.stage_changed",
                actor_label=SYSTEM,
                target=request,
                summary=f"Moved from Approved to School created · {school.address}",
            )


def _notify_failure(school: School, step_label: str, error: Exception) -> None:
    from apps.console import roles
    from apps.console.selectors import staff_with_permission
    from apps.notifications import events
    from apps.notifications.services import notify

    notify(
        events.JOB_FAILED,
        recipients=[a.user for a in staff_with_permission(roles.DATABASES_MANAGE)],
        title=f"Setup failed for {school.name}",
        body=f"{step_label} · {str(error)[:150]}",
        link=f"/schools/{school.public_id}/provisioning",
        action_label="Retry",
        target=school,
        sms_text=f"{settings.PRODUCT_NAME}: setup failed for {school.name} at {step_label}.",
    )


def trial_end(start, trial_days: int):
    return start + timedelta(days=trial_days) if trial_days else None


def ensure_plans() -> None:
    Plan.ensure_defaults()

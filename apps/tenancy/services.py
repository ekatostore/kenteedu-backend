"""Creating schools and starting their setup (screen 04)."""

from django.db import transaction
from django.utils import timezone

from apps.audit.services import record_event
from apps.core.errors import ApiError, Conflict
from apps.onboarding.models import OnboardingRequest

from . import provisioning, statuses
from .console_serializers import default_trial_end, slug_problem
from .models import DatabaseServer, ProvisioningRun, School, Subscription
from .naming import database_name_for


def create_school(data: dict, *, by, request=None) -> tuple[School, ProvisioningRun | None]:
    """Save the school and its subscription; unless it's a draft, start provisioning."""
    admin = data["admin"]
    plan_data = data["subscription"]
    onboarding_request = None
    if data.get("onboarding_request"):
        onboarding_request = OnboardingRequest.objects.filter(
            public_id=data["onboarding_request"]
        ).first()
        if onboarding_request is None:
            raise ApiError("That join request doesn’t exist.", code="invalid_request")

    with transaction.atomic():
        problem = slug_problem(data["slug"])  # re-checked inside the transaction
        if problem:
            raise Conflict(problem, code="slug_taken")
        school = School.objects.create(
            name=data["name"].strip(),
            school_type=data.get("school_type", ""),
            region=data.get("region", ""),
            city=data.get("city", "").strip(),
            official_email=data["official_email"].lower(),
            phone=data["phone"],
            slug=data["slug"],
            admin_name=admin["full_name"].strip(),
            admin_email=admin["email"],
            admin_phone=admin.get("phone", ""),
            send_invitation=data["send_invitation"],
            database_name=database_name_for(data["slug"]),
            database_server=data.get("database_server") or DatabaseServer.default(),
            seed_defaults=data["seed_defaults"],
            allowed_modules=data["allowed_modules"],
            onboarding_request=onboarding_request,
            status=statuses.DRAFT,
            created_by=by.user,
        )
        starts_on = plan_data.get("starts_on") or timezone.localdate()
        trial_end = default_trial_end(starts_on, plan_data["trial_days"])
        Subscription.objects.create(
            school=school,
            plan=plan_data["plan"],
            status=Subscription.Status.TRIAL if trial_end else Subscription.Status.ACTIVE,
            estimated_students=plan_data["estimated_students"],
            discount=plan_data["discount"],
            starts_on=starts_on,
            trial_ends_on=trial_end,
        )
        record_event(
            "school.created",
            actor=by.user,
            target=school,
            summary=f"{school.name} · {school.address}"
            + (" · saved as draft" if data["draft"] else ""),
            request=request,
        )
        run = None if data["draft"] else start(school, by=by)
    return school, run


def start(school: School, *, by) -> ProvisioningRun:
    """Start (or resume) provisioning. Must run inside a transaction."""
    if school.status not in {statuses.DRAFT, statuses.FAILED}:
        raise ApiError(
            f"This school is {statuses.label(school.status)}; there’s nothing to set up.",
            code="invalid_status",
        )
    if school.provisioning_runs.filter(
        status__in=[ProvisioningRun.Status.QUEUED, ProvisioningRun.Status.RUNNING]
    ).exists():
        raise Conflict("Setup is already running for this school.", code="already_running")
    School.objects.filter(pk=school.pk).update(status=statuses.PROVISIONING)
    school.refresh_from_db()
    school.save(update_fields=["updated_at"])  # clears the lookup cache
    run = provisioning.new_run(school, by=by.user if by else None)
    from .tasks import provision_school

    transaction.on_commit(lambda: provision_school.delay(run.pk))
    return run

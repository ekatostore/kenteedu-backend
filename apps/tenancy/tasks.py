"""Background jobs: provisioning, admin invitations, migrations, suspension emails."""

import logging

from celery import shared_task
from django.conf import settings

from apps.core.ghana import format_ghana_phone
from apps.messaging.errors import SendError, retry_delay
from apps.messaging.services import send_email, send_sms
from apps.school.models import INVITATION_HOURS, SchoolInvitation

from . import databases, provisioning, rollouts
from .context import use_school_database
from .lifecycle import REASONS
from .models import MigrationRollout, School

logger = logging.getLogger(__name__)
MAX_RETRIES = 6


@shared_task(soft_time_limit=900, time_limit=960)
def provision_school(run_id: int) -> None:
    provisioning.run(run_id)


@shared_task(soft_time_limit=3300, time_limit=3600)
def run_rollout(rollout_id: int) -> None:
    rollouts.run(MigrationRollout.objects.get(pk=rollout_id))


@shared_task(bind=True, max_retries=MAX_RETRIES)
def send_admin_invitation(self, school_pk: int, invitation_pk: int, url: str) -> None:
    school = School.objects.select_related("database_server").get(pk=school_pk)
    alias = databases.register(school)
    with use_school_database(alias):
        invitation = SchoolInvitation.objects.filter(pk=invitation_pk).first()
    if invitation is None or not invitation.is_usable():
        return
    # Sent from the platform: the message log entry lives in the platform database.
    key = f"school:{school.pk}:invitation:{invitation.token_hash}"
    try:
        send_email(
            to=[invitation.email],
            template="school_admin_invitation",
            context={
                "school": school,
                "invitation": invitation,
                "url": url,
                "hours": INVITATION_HOURS,
            },
            purpose="school.admin_invitation",
            idempotency_key=f"{key}:email",
            redact_body=True,
        )
        if invitation.phone:
            send_sms(
                to=[invitation.phone],
                message=(
                    f"{settings.PRODUCT_NAME}: {school.name} is ready. Check {invitation.email} "
                    f"for your invitation to set up your school (link expires in "
                    f"{INVITATION_HOURS // 24} days)."
                ),
                purpose="school.admin_invitation",
                idempotency_key=f"{key}:sms",
            )
    except SendError as error:
        if error.retryable and self.request.retries < MAX_RETRIES:
            raise self.retry(exc=error, countdown=retry_delay(self.request.retries)) from error
        logger.error("Invitation for %s not sent: %s", invitation.email, error)


@shared_task(bind=True, max_retries=MAX_RETRIES)
def send_suspension_email(self, school_pk: int) -> None:
    school = School.objects.get(pk=school_pk)
    recipients = sorted({school.admin_email.lower(), school.official_email.lower()})
    try:
        send_email(
            to=recipients,
            template="school_suspended",
            context={
                "school": school,
                "reason": REASONS.get(school.suspension_reason, ""),
                "support_phone": format_ghana_phone(settings.SUPPORT_PHONE)
                if settings.SUPPORT_PHONE
                else "",
            },
            purpose="school.suspended",
            idempotency_key=f"school:{school.pk}:suspended:{school.suspended_at:%Y%m%d%H%M%S}",
        )
    except SendError as error:
        if error.retryable and self.request.retries < MAX_RETRIES:
            raise self.retry(exc=error, countdown=retry_delay(self.request.retries)) from error
        logger.error("Suspension email for %s not sent: %s", school.slug, error)

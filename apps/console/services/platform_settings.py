"""Reading and changing platform settings (screen 18)."""

from django.db import transaction

from apps.audit.services import record_event

from ..models import PlatformSettings, StaffAccount

# Field → how it reads in the audit log.
LABELS = {
    "company_name": "Company name",
    "company_tin": "TIN",
    "support_phone": "Support phone",
    "support_email": "Support email",
    "onboarding_alert_emails": "Onboarding alerts go to",
    "custom_domains_enabled": "Custom domains add-on",
    "support_sign_in_requires_school_approval": "Support sign-in needs school approval",
    "support_sign_in_super_admin_only": "Support sign-in for Super Admin only",
    "require_two_step_for_school_admins": "2-step for school admins",
    "lockout_threshold": "Lock after failed sign-ins",
}


def _show(value) -> str:
    if isinstance(value, bool):
        return "on" if value else "off"
    if isinstance(value, list):
        return ", ".join(value) or "nobody"
    return str(value) if value not in ("", None) else "empty"


def update(changes: dict, *, by: StaffAccount, request=None) -> PlatformSettings:
    with transaction.atomic():
        current = PlatformSettings.objects.select_for_update().get(pk=PlatformSettings.load().pk)
        diffs = []
        for field, value in changes.items():
            before = getattr(current, field)
            if before != value:
                diffs.append((field, before, value))
                setattr(current, field, value)
        if not diffs:
            return current
        current.updated_by = by.user
        current.save()
        if any(field == "require_two_step_for_school_admins" for field, _, _ in diffs):
            from apps.access.platform_rules import forget

            transaction.on_commit(forget)
        record_event(
            "platform_settings.changed",
            actor=by.user,
            target=current,
            summary="; ".join(f"{LABELS.get(f, f)} {_show(b)} → {_show(a)}" for f, b, a in diffs),
            metadata={f: {"from": b, "to": a} for f, b, a in diffs},
            request=request,
        )
    return current


def alert_emails() -> list[str]:
    """The shared inboxes for new join requests (screen 13's "Also email")."""
    return list(PlatformSettings.load().onboarding_alert_emails)

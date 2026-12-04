"""Message templates (screen 07/06). System templates (Student absent, Report card ready)
are created with the defaults the first time they're needed; schools edit their wording,
choose channels and can turn "Send automatically" off. Their own templates (Emergency closure)
are used from the announcement form."""

from django.utils import timezone

from apps.audit.services import record_event
from apps.core.errors import ApiError, Conflict
from apps.core.ghana import format_ghana_phone
from apps.tenancy.context import atomic, on_commit

from .. import rules
from ..models import MessageTemplate


def ensure_defaults() -> None:
    have = set(MessageTemplate.all_objects.exclude(key="").values_list("key", flat=True))
    for key, trigger in rules.TRIGGERS.items():
        if key not in have:
            MessageTemplate.objects.create(
                key=key,
                name=trigger.name,
                sms_text=trigger.sms,
                email_subject=trigger.email_subject,
                email_text=trigger.email_text,
                app_text=trigger.app,
                channels=list(trigger.channels),
                auto=True,
            )


def all_templates():
    ensure_defaults()
    return MessageTemplate.objects.order_by("-key", "name")


def system(key: str) -> MessageTemplate:
    ensure_defaults()
    return MessageTemplate.objects.get(key=key)


def allowed_placeholders(template: MessageTemplate | None, key: str = "") -> tuple[str, ...]:
    key = template.key if template is not None else key
    trigger = rules.TRIGGERS.get(key)
    return trigger.placeholders if trigger else rules.MANUAL_PLACEHOLDERS


def _check(data: dict, allowed) -> None:
    for field in ("sms_text", "email_subject", "email_text", "app_text"):
        unknown = rules.unknown_placeholders(data.get(field, ""), allowed)
        if unknown:
            raise ApiError(
                f"{{{unknown[0]}}} can’t be used in this template.",
                code="unknown_placeholder",
                extra={field: [f"Use only: {', '.join('{' + p + '}' for p in allowed)}."]},
            )
    channels = data.get("channels")
    if channels is not None and any(c not in rules.CHANNELS for c in channels):
        raise ApiError("Unknown channel.", code="invalid")


def save(
    data: dict, *, template: MessageTemplate | None = None, by=None, request=None
) -> MessageTemplate:
    _check(data, allowed_placeholders(template))
    with atomic():
        if template is None:
            template = MessageTemplate(key="")
        for field in (
            "name",
            "sms_text",
            "email_subject",
            "email_text",
            "app_text",
            "channels",
            "auto",
        ):
            if field in data:
                setattr(template, field, data[field])
        template.save()
        record_event(
            "communication.template_saved",
            actor=by,
            target=template,
            summary=template.name,
            request=request,
        )
    return template


def delete(template: MessageTemplate, *, by=None, request=None) -> None:
    if template.key:
        raise Conflict(
            "System templates can’t be deleted. Turn “Send automatically” off instead.",
            code="system_template",
        )
    with atomic():
        template.delete(by=by)
        record_event(
            "communication.template_deleted",
            actor=by,
            target=template,
            summary=template.name,
            request=request,
        )


def school_values(school) -> dict:
    from apps.access.services.common import school_url
    from apps.school.models import SchoolProfile

    profile = SchoolProfile.objects.filter(pk=1).first()
    return {
        "school_name": (profile.short_name or profile.name)
        if profile
        else (school.name if school else ""),
        "school_phone": format_ghana_phone(profile.phone) if profile and profile.phone else "",
        "portal_link": school_url(school, "/") if school else "",
        "date": f"{timezone.localdate():%d %b %Y}",
    }


def text_for(school, key: str, channel: str, values: dict) -> str | None:
    """The filled-in text a trigger sends on a channel, or None (off, or not automatic)."""
    template = system(key)
    if not template.auto or channel not in template.channels:
        return None
    raw = {"sms": template.sms_text, "app": template.app_text, "email": template.email_text}[
        channel
    ]
    if not raw.strip():
        return None
    return rules.render(raw, {**school_values(school), **values})


def subject_for(school, key: str, values: dict) -> str:
    return rules.render(system(key).email_subject, {**school_values(school), **values})


def send_test(school, template: MessageTemplate, channel: str, account) -> str:
    """ "Send test to me": the sample values, to my own phone or email."""
    from apps.access.tasks import send_school_email, send_school_sms

    values = {**rules.PLACEHOLDERS, **school_values(school)}
    user = account.user
    key = f"template-test:{template.public_id}:{channel}:{timezone.now().timestamp()}"
    if channel == "sms":
        if not user.phone:
            raise ApiError("Add a phone number to your profile to get a test SMS.", code="no_phone")
        text = rules.render(template.sms_text, values)
        on_commit(
            lambda: send_school_sms.delay(
                school.pk, [user.phone], text, "communication.template_test", key, False
            )
        )
        return user.phone
    if channel == "email":
        if not user.email:
            raise ApiError(
                "Add an email address to your profile to get a test email.", code="no_email"
            )
        context = {
            "subject": rules.render(template.email_subject, values) or template.name,
            "text": rules.render(template.email_text, values),
            "school_name": values["school_name"],
        }
        on_commit(
            lambda: send_school_email.delay(
                school.pk,
                [user.email],
                "school_message",
                context,
                "communication.template_test",
                key,
            )
        )
        return user.email
    raise ApiError("Tests go by SMS or email.", code="invalid")

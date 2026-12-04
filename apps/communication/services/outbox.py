"""Telling a student's primary guardian something with a template: a guardian with a portal
account gets the channels they chose (and an in-app notice when there's an event for it);
others get the SMS and, if they have an address, the email. Each message has a key, so the
same thing is never sent twice."""

from dataclasses import dataclass

from apps.tenancy.context import on_commit

from . import notify as notifier
from . import templates


@dataclass
class Told:
    sms: int = 0
    email: int = 0
    app: int = 0


def tell_guardian(
    school,
    student,
    template: str,
    values: dict,
    *,
    key: str,
    event: str | None,
    sms: bool = True,
    email: bool = True,
    link: str = "",
) -> Told:
    from apps.access.tasks import send_school_email, send_school_sms
    from apps.attendance.services import primary_guardians

    told = Told()
    guardian_link = primary_guardians([student.pk]).get(student.pk)
    if guardian_link is None:
        return told
    guardian = guardian_link.guardian
    values = {
        "student_first_name": student.first_name,
        "student_name": student.short_name,
        **values,
    }
    sms_text = templates.text_for(school, template, "sms", values) if sms else None
    email_text = templates.text_for(school, template, "email", values) if email else None
    subject = templates.subject_for(school, template, values) if email_text else ""
    app_text = templates.text_for(school, template, "app", values)
    account = guardian.account
    if account is not None and account.status == "active" and event is not None:
        delivery = notifier.notify(
            school,
            event,
            accounts=[account],
            title=app_text or subject or template,
            link=link,
            dedupe=key,
            sms_text=sms_text,
            email=(subject, email_text) if email_text else None,
        )
        return Told(sms=delivery.sms, email=delivery.email, app=delivery.in_app)
    if sms_text and guardian.phone:
        on_commit(
            lambda: send_school_sms.delay(
                school.pk, [guardian.phone], sms_text, f"guardian.{template}", f"{key}:sms", False
            )
        )
        told.sms = 1
    if email_text and guardian.email:
        context = {
            "subject": subject,
            "text": email_text,
            "school_name": templates.school_values(school)["school_name"],
        }
        on_commit(
            lambda: send_school_email.delay(
                school.pk,
                [guardian.email],
                "school_message",
                context,
                f"guardian.{template}",
                f"{key}:email",
            )
        )
        told.email = 1
    return told

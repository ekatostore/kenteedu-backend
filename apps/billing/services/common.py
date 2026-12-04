"""What the billing services share: who to bill, the invoice history, audit events, and
sending messages from the platform (never a school's message log)."""

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.tenancy.context import use_platform_database

from .. import rules
from ..models import BillingProfile, Invoice, InvoiceEvent


def as_school(school):
    """The platform School record, given it or a request's SchoolRoute."""
    from apps.tenancy.models import School

    if isinstance(school, School):
        return school
    return School.objects.get(pk=school.pk)


def profile(school) -> BillingProfile:
    """The school's billing details (unsaved defaults if it has none yet)."""
    school = as_school(school)
    found = BillingProfile.objects.filter(school_id=school.pk).first()
    return found or BillingProfile(school=school)


def contact(school) -> dict:
    """Where invoices, reminders and receipts go: the billing contact, or the school."""
    school = as_school(school)
    details = profile(school)
    return {
        "name": details.contact_name or school.admin_name,
        "role": details.contact_role,
        "email": details.email or school.admin_email or school.official_email,
        "phone": details.phone or school.admin_phone or school.phone,
        "tax_id": details.tax_id,
    }


def billed_to(school) -> dict:
    school = as_school(school)
    who = contact(school)
    return {
        "school": school.name,
        "tenant": f"{school.slug} · {school.tenant_code}",
        "contact": who["name"],
        "email": who["email"],
        "tax_id": who["tax_id"],
    }


def event(invoice: Invoice, kind: str, text: str, *, by=None, at=None) -> InvoiceEvent:
    return InvoiceEvent.objects.create(
        invoice=invoice, kind=kind, text=text[:200], occurred_at=at or timezone.now(), by=by
    )


def audit(
    action: str,
    *,
    target,
    summary: str,
    actor=None,
    actor_label: str = "",
    request=None,
    metadata=None,
) -> None:
    """Platform audit log (screen 02/17), even from a school's request."""
    from apps.audit.services import record_event

    with use_platform_database():
        record_event(
            action,
            target=target,
            actor=actor,
            actor_label=actor_label,
            summary=summary,
            request=request if actor is not None else None,
            metadata=metadata,
            using="default",
        )


def school_link(school, path: str = "/settings/subscription") -> str:
    return settings.SCHOOL_URL_TEMPLATE.format(slug=school.slug) + path


def console_link(invoice: Invoice) -> str:
    return f"{settings.CONSOLE_URL}/billing/invoices/{invoice.number}"


def amount_text(value) -> str:
    return rules.cedis(value)


def after_commit(func) -> None:
    """Platform-database on_commit."""
    transaction.on_commit(func, using="default")

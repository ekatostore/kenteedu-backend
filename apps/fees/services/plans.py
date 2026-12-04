"""Payment plans ("Promised to pay", 08/14): instalments that add up to the balance."""

from django.utils import timezone

from apps.audit.services import record_event
from apps.core.errors import ApiError, Conflict
from apps.tenancy.context import atomic

from .. import rules
from ..models import Invoice, PaymentPlan


def save(
    invoice: Invoice, instalments: list[dict], *, note: str = "", by=None, request=None
) -> PaymentPlan:
    if invoice.state != Invoice.State.ISSUED or invoice.balance <= 0:
        raise Conflict("There’s nothing owing on this invoice.", code="nothing_owing")
    parsed = [rules.Instalment(i["due_on"], rules.money(i["amount"])) for i in instalments]
    limit = invoice.structure.max_instalments if invoice.structure else None
    problems = rules.plan_problems(
        parsed, balance=invoice.balance, max_count=limit, today=timezone.localdate()
    )
    if problems:
        raise ApiError(problems[0], code="invalid", extra={"instalments": problems})
    with atomic():
        invoice.plans.all().delete()  # one plan at a time; the old one stays in history
        plan = PaymentPlan.objects.create(
            invoice=invoice,
            note=note,
            created_by=by,
            instalments=[{"due_on": i.due_on.isoformat(), "amount": str(i.amount)} for i in parsed],
        )
        record_event(
            "fees.plan_saved",
            actor=by,
            target=invoice,
            summary=f"{invoice.number}: {len(parsed)} instalments",
            request=request,
        )
    return plan

"""Plans, discounts and the first-invoice estimate on screen 04. Pure Python.

Invoices, billing periods and payments are in apps.billing (Phase 14).
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

DISCOUNTS = {
    "none": ("None", 0),
    "early_adopter": ("Early adopter", 10),
    "sister_school": ("Sister school", 15),
}
TRIAL_DAYS = (0, 14, 30)


@dataclass(frozen=True)
class PlanTerms:
    code: str
    label: str
    price_per_student: int | Decimal  # GH₵
    per: str  # "term" or "year"
    grace_days: int


DEFAULT_PLANS = (
    PlanTerms("term", "Term plan", 25, "term", 14),
    PlanTerms("yearly", "Yearly plan", 65, "year", 30),
)
# Screen 02/07's other fields, for a new installation.
DEFAULT_PLAN_EXTRAS = {
    "term": {"minimum_charge": 2500, "free_sms_credits": 10_000},
    "yearly": {"minimum_charge": 2500, "free_sms_credits": 30_000},
}


def _amount(value) -> str:
    """16250 → '16,250'; 25.50 → '25.50'."""
    number = Decimal(str(value))
    if number == number.to_integral_value():
        return f"{int(number):,}"
    return f"{number:,.2f}"


def discounted(amount: int, discount: str) -> int:
    percent = DISCOUNTS.get(discount, ("", 0))[1]
    return round(amount * (100 - percent) / 100)


def first_invoice(plan: PlanTerms, *, students: int, discount: str, issued_on: date) -> dict:
    """'650 students × GH₵ 25 = GH₵ 16,250 for Term 1, issued on 14 Dec 2026.'"""
    gross = students * plan.price_per_student
    total = discounted(gross, discount)
    period = "Term 1" if plan.per == "term" else "the year"
    when = f"{issued_on.day} {issued_on:%b %Y}"
    sentence = (
        f"{students:,} students × GH₵ {_amount(plan.price_per_student)} = GH₵ {_amount(gross)}"
    )
    if total != gross:
        sentence += f", GH₵ {_amount(total)} after the {DISCOUNTS[discount][1]}% discount"
    sentence += f" for {period}, issued on {when}."
    return {
        "students": students,
        "gross": gross,
        "total": total,
        "issued_on": issued_on,
        "currency": "GHS",
        "sentence": sentence,
    }

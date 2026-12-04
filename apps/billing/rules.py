"""Platform billing rules with no database: money, billing periods, invoice lines, reminder
days, statuses and the wording schools see. Pure Python, tested in tests/test_rules.py.

How a subscription is billed (docs/phase-14-billing.md):

- A subscription covers one period at a time: a term (Term plan) or three terms (Yearly
  plan), taken from the school's own academic calendar. The period's last day is the
  renewal date ("Renews 18 Dec").
- The next period's invoice is issued 14 days before the renewal date, counting the
  students enrolled that day. It's due on the renewal date. Reminders go 14, 7 and 1 days
  before it (the 14-day one is the invoice itself).
- After the due date comes the plan's grace period (14 or 30 days). When that's over and
  the invoice still isn't paid, the policy applies: read-only (default), locked, or a
  reminder only.

Money is Decimal, rounded to the pesewa (halves up). Paystack takes pesewas.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

ZERO = Decimal("0.00")
CENT = Decimal("0.01")

CYCLES = {"term": "Every term", "year": "Every academic year"}
TERMS_PER_YEAR = 3
AFTER_GRACE = {
    "read_only": "Read-only access (view and export data, no changes)",
    "lock": "Lock access completely",
    "remind": "Keep full access and only remind",
}
REMINDER_DAYS = (14, 7, 1)  # before the renewal (due) date
INVOICE_LEAD_DAYS = 14  # the next period's invoice is issued this long before renewal
GRACE_CHOICES = (0, 7, 14, 21, 30, 45, 60)
# When the school hasn't set up the coming term(s) yet, the period is estimated.
FALLBACK_TERM_DAYS = 121
FALLBACK_YEAR_DAYS = 365
MAX_STUDENTS = 100_000

ADDON_CHARGES = {"once": "One-off purchase", "term": "Every term", "year": "Every year"}
ADDON_APPLIES = {
    "all": "Both plans",
    "term": "Term plan",
    "yearly": "Yearly plan",
    "none": "One-off",
}

METHODS = {
    "momo": "Mobile Money",
    "bank": "Bank transfer",
    "card": "Card",
    "cash": "Cash",
    "cheque": "Cheque",
}
NETWORKS = {"mtn": "MTN", "telecel": "Telecel", "airteltigo": "AirtelTigo"}
CHECKOUT_METHODS = {"momo": "Mobile Money", "card": "Bank card", "bank": "Bank transfer (invoice)"}

INVOICE_STATUSES = {
    "trial": "Trial",
    "sent": "Sent",
    "part_paid": "Part paid",
    "paid": "Paid",
    "overdue": "Overdue",
    "overdue_read_only": "Overdue · read-only",
    "overdue_locked": "Overdue · locked",
    "void": "Void",
}
RENEWAL_STATUSES = {
    "paid": "Paid",
    "invoice_sent": "Invoice sent",
    "due_soon": "Due soon",
    "overdue": "Overdue",
}


# --- money ------------------------------------------------------------------------------------


def money(value) -> Decimal:
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


def cedis(value) -> str:
    """'GH₵ 9,600.00' (invoices, receipts)."""
    return f"GH₵ {money(value):,.2f}"


def cedis_short(value) -> str:
    """'GH₵ 31,200' — whole cedis without the pesewas, otherwise 'GH₵ 31,200.50'."""
    amount = money(value)
    if amount == amount.to_integral_value():
        return f"GH₵ {int(amount):,}"
    return f"GH₵ {amount:,.2f}"


def ghs(value) -> str:
    """'GHS 9,600.00': SMS and PDFs (the cedi sign isn't a plain SMS character)."""
    return f"GHS {money(value):,.2f}"


def pesewas(value) -> int:
    return int((money(value) * 100).to_integral_value(rounding=ROUND_HALF_UP))


def from_pesewas(amount: int) -> Decimal:
    return money(Decimal(int(amount)) / 100)


def day_month_year(day: date) -> str:
    """'18 Dec 2026' (no %-d: Windows doesn't have it)."""
    return f"{day.day} {day:%b %Y}"


def day_month(day: date) -> str:
    return f"{day.day} {day:%b}"


# --- periods ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class TermDates:
    """One term of the school's academic calendar."""

    year: str  # "2026/27"
    number: int
    name: str  # "Term 1"
    starts_on: date
    ends_on: date


@dataclass(frozen=True)
class Period:
    starts_on: date
    ends_on: date
    label: str  # "Term 2 · 2026/27", "2026/27", "Trial"
    terms: int  # terms covered: 1, 3, or 0 for a trial
    estimated: bool = False  # the school hasn't set up these terms yet
    includes_year_start: bool = False  # covers a Term 1 (yearly add-ons are charged then)

    @property
    def renewal_on(self) -> date:
        return self.ends_on

    def as_dict(self) -> dict:
        return {
            "starts_on": self.starts_on,
            "ends_on": self.ends_on,
            "label": self.label,
            "terms": self.terms,
            "estimated": self.estimated,
        }


def short_year(name: str) -> str:
    """'2026/2027' → '2026/27' (names already short are kept)."""
    first, sep, second = name.partition("/")
    if sep and len(first) == 4 and len(second) == 4:
        return f"{first}/{second[2:]}"
    return name


def _label(chosen: Sequence[TermDates], per: str) -> str:
    if per == "term":
        term = chosen[0]
        return f"{term.name} · {term.year}"
    first, last = chosen[0], chosen[-1]
    if first.number == 1 and first.year == last.year:
        return first.year
    return f"{first.name} {first.year} – {last.name} {last.year}"


def next_period(per: str, terms: Iterable[TermDates], *, after: date) -> Period:
    """The billing period that starts the day after `after` (the current period's last day,
    or the day before a new school's start).

    It runs to the end of the next term (Term plan) or of the third term from there (Yearly
    plan), including the holiday before it. A term already under way counts: a school whose
    trial ends mid-term pays for that term.
    """
    start = after + timedelta(days=1)
    count = 1 if per == "term" else TERMS_PER_YEAR
    upcoming = sorted((t for t in terms if t.ends_on >= start), key=lambda t: t.starts_on)
    chosen = upcoming[:count]
    if len(chosen) == count:
        return Period(
            starts_on=start,
            ends_on=chosen[-1].ends_on,
            label=_label(chosen, per),
            terms=count,
            includes_year_start=any(t.number == 1 for t in chosen),
        )
    days = FALLBACK_TERM_DAYS if per == "term" else FALLBACK_YEAR_DAYS
    label = "Next term" if per == "term" else f"12 months from {day_month_year(start)}"
    return Period(
        starts_on=start,
        ends_on=start + timedelta(days=days - 1),
        label=label,
        terms=count,
        estimated=True,
        includes_year_start=per != "term",
    )


def trial_period(starts_on: date, trial_ends_on: date) -> Period:
    return Period(starts_on=starts_on, ends_on=trial_ends_on, label="Trial", terms=0)


def issue_on(period: Period) -> date:
    """When the invoice for `period` goes out: 14 days before its renewal date (the day
    before it starts)."""
    return period.starts_on - timedelta(days=1 + INVOICE_LEAD_DAYS)


def due_on(period: Period, issued_on: date) -> date:
    """Due on the renewal date, the day before the period starts. An invoice issued later
    than that (a new school, a late job) is due the day it's issued."""
    return max(period.starts_on - timedelta(days=1), issued_on)


def grace_ends_on(due: date, grace_days: int) -> date:
    return due + timedelta(days=grace_days)


def reminder_due(
    *, due: date, issued_on: date, today: date, sent: Iterable[int], days=REMINDER_DAYS
) -> int | None:
    """Which "N days before renewal" reminder to send today, if any.

    Reminders falling on or before the issue day are skipped (the invoice email covers
    them). If the job missed a day, only the most recent one goes out.
    """
    if today > due:
        return None
    sent = set(sent)
    candidates = [d for d in days if d not in sent and issued_on < due - timedelta(days=d) <= today]
    return min(candidates) if candidates else None


# --- invoice lines ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Line:
    kind: str  # plan, minimum, discount, addon, credit, tax, custom
    description: str
    quantity: int
    unit_price: Decimal
    amount: Decimal

    def as_dict(self) -> dict:
        return {
            "kind": self.kind,
            "description": self.description,
            "quantity": self.quantity,
            "unit_price": self.unit_price,
            "amount": self.amount,
        }


@dataclass(frozen=True)
class Bill:
    lines: tuple[Line, ...]
    subtotal: Decimal  # before tax and credit
    tax: Decimal
    credit: Decimal
    total: Decimal

    def charge_lines(self) -> list[Line]:
        return [line for line in self.lines if line.kind not in {"tax", "credit"}]


@dataclass(frozen=True)
class AddOnCharge:
    name: str
    quantity: int
    unit_price: Decimal


def addon_quantity(charge: str, period: Period, quantity: int) -> int:
    """How many of a recurring add-on a period's invoice carries: per term × terms covered,
    per year once when the period covers a Term 1 (or is estimated)."""
    if charge == "term":
        return quantity * max(period.terms, 1)
    if charge == "year":
        return quantity if period.includes_year_start else 0
    return quantity  # "once": bought for this invoice


def build_bill(
    *,
    plan_label: str,
    price_per_student,
    students: int,
    period_label: str,
    counted_on: date,
    minimum=ZERO,
    discount_percent: int = 0,
    discount_label: str = "",
    addons: Iterable[AddOnCharge] = (),
    extra: Iterable[Line] = (),
    credit=ZERO,
    credit_label: str = "Credit from an earlier invoice",
    tax_lines: Iterable[tuple[str, Decimal]] = (),
) -> Bill:
    """A period invoice: students × price, the discount, add-ons, a top-up to the minimum
    charge, tax lines, then any credit. Never below zero."""
    price = money(price_per_student)
    lines: list[Line] = []
    plan_amount = money(price * students)
    lines.append(
        Line(
            "plan",
            f"{plan_label} — {period_label} (students enrolled on {day_month(counted_on)})",
            students,
            price,
            plan_amount,
        )
    )
    if discount_percent:
        off = money(plan_amount * discount_percent / 100)
        if off:
            lines.append(Line("discount", f"{discount_label} ({discount_percent}%)", 1, -off, -off))
    for addon in addons:
        if addon.quantity <= 0:
            continue
        unit = money(addon.unit_price)
        lines.append(Line("addon", addon.name, addon.quantity, unit, money(unit * addon.quantity)))
    lines.extend(extra)
    subtotal = money(sum((line.amount for line in lines), ZERO))
    minimum = money(minimum)
    if subtotal < minimum:
        top_up = minimum - subtotal
        lines.append(
            Line(
                "minimum", f"Minimum charge per invoice ({cedis_short(minimum)})", 1, top_up, top_up
            )
        )
        subtotal = minimum
    return finish_bill(
        lines, subtotal=subtotal, credit=credit, credit_label=credit_label, tax_lines=tax_lines
    )


def finish_bill(
    lines: list[Line],
    *,
    subtotal: Decimal,
    credit=ZERO,
    credit_label: str = "Credit from an earlier invoice",
    tax_lines: Iterable[tuple[str, Decimal]] = (),
) -> Bill:
    lines = list(lines)
    tax = ZERO
    for name, percent in tax_lines:
        amount = money(subtotal * Decimal(str(percent)) / 100)
        if amount:
            lines.append(
                Line("tax", f"{name} ({Decimal(str(percent)).normalize()}%)", 1, amount, amount)
            )
            tax += amount
    gross = subtotal + tax
    credit = min(money(credit), gross)
    if credit:
        lines.append(Line("credit", credit_label, 1, -credit, -credit))
    return Bill(tuple(lines), subtotal, money(tax), credit, money(gross - credit))


def custom_bill(
    items: Iterable[tuple[str, int, Decimal]], *, tax_lines: Iterable[tuple[str, Decimal]] = ()
) -> Bill:
    """A hand-made invoice (add-ons, data migration...)."""
    lines = [
        Line("custom", name, quantity, money(price), money(money(price) * quantity))
        for name, quantity, price in items
        if quantity > 0
    ]
    subtotal = money(sum((line.amount for line in lines), ZERO))
    return finish_bill(lines, subtotal=subtotal, tax_lines=tax_lines)


# --- plans as schools see them -----------------------------------------------------------------


def savings_percent(term_price, yearly_price) -> int:
    """'saves 13%': a year on the Yearly plan against three term invoices."""
    three_terms = money(term_price) * TERMS_PER_YEAR
    if three_terms <= 0:
        return 0
    return int(((1 - money(yearly_price) / three_terms) * 100).to_integral_value(ROUND_HALF_UP))


def yearly_saving(term_price, yearly_price, students: int) -> Decimal:
    """'You save GH₵ 12,480 compared with three term invoices.'"""
    return money((money(term_price) * TERMS_PER_YEAR - money(yearly_price)) * students)


def cycle_blurb(per: str, *, saving: int = 0) -> str:
    if per == "term":
        return "Billed 3 times a year at the start of each term"
    text = "Billed once at the start of the academic year"
    return f"{text} · saves {saving}%" if saving > 0 else text


def school_blurb(per: str) -> str:
    if per == "term":
        return "Billed at the start of each term, 3 times a year"
    return "Billed once at the start of the academic year"


def unit(per: str) -> str:
    return "per student / term" if per == "term" else "per student / year"


def plan_features(
    *,
    per: str,
    free_sms: int,
    grace_days: int,
    includes_optional: bool,
    term_price=None,
    price=None,
) -> list[str]:
    """The ticks on the plan cards (09/07)."""
    if per == "term":
        features = ["Pay term by term", "All core modules"]
        if includes_optional:
            features.append("Optional modules your plan allows")
        if free_sms:
            features.append(f"{free_sms:,} SMS credits per term")
        return features
    features = []
    if term_price is not None and price is not None:
        per_student = money(money(term_price) * TERMS_PER_YEAR - money(price))
        pct = savings_percent(term_price, price)
        if per_student > 0:
            features.append(f"Save {cedis_short(per_student)} per student ({pct}%)")
    features.append("All core modules")
    if free_sms:
        features.append(f"{free_sms:,} SMS credits per year")
    features.append(f"{grace_days}-day grace period")
    return features


def addon_price(price, charge: str, *, is_minimum: bool) -> str:
    """'GH₵ 250', 'GH₵ 120 / term', 'GH₵ 300 / year', 'From GH₵ 1,500'."""
    text = cedis_short(price)
    if is_minimum:
        text = f"From {text}"
    if charge == "term":
        text += " / term"
    elif charge == "year":
        text += " / year"
    return text


def students_problem(requested: int, counted: int) -> str | None:
    if requested < counted:
        return f"There are {counted:,} active students today. Bill at least that many."
    if requested > MAX_STUDENTS:
        return f"That's more than {MAX_STUDENTS:,} students."
    return None


# --- statuses and wording ------------------------------------------------------------------------


def invoice_status(
    *,
    voided: bool,
    trial: bool,
    total,
    paid,
    due: date,
    today: date,
    school_held: str = "",  # "read_only" or "lock" when this invoice put the school there
) -> str:
    if voided:
        return "void"
    if trial:
        return "trial"
    total, paid = money(total), money(paid)
    if paid >= total:
        return "paid"
    if today > due:
        if school_held == "read_only":
            return "overdue_read_only"
        if school_held == "lock":
            return "overdue_locked"
        return "overdue"
    return "part_paid" if paid > 0 else "sent"


def days_overdue(due: date, today: date) -> int:
    return max((today - due).days, 0)


def overdue_label(status: str, due: date, today: date) -> str:
    """'Overdue · 28 days' on the invoice."""
    label = INVOICE_STATUSES.get(status, status)
    if status.startswith("overdue"):
        days = days_overdue(due, today)
        return f"Overdue · {days} day{'s' if days != 1 else ''}"
    return label


def renewal_status(invoice_status_key: str | None) -> str:
    """Upcoming renewals (02/02): the next period's invoice, if there is one yet."""
    if invoice_status_key is None:
        return "due_soon"
    if invoice_status_key == "paid":
        return "paid"
    if invoice_status_key.startswith("overdue"):
        return "overdue"
    return "invoice_sent"


@dataclass(frozen=True)
class NoticeFacts:
    plan_label: str
    school_status: str  # tenancy status: trial, active, read_only...
    trial_ends_on: date | None
    invoice_number: str | None  # the oldest unpaid subscription invoice
    balance: Decimal | None
    due: date | None
    grace_end: date | None
    grace_days: int


def notice(facts: NoticeFacts, today: date) -> dict | None:
    """The banner at the top of the school app (09/09) and on Settings → Subscription."""
    if facts.school_status == "read_only" and facts.due is not None:
        return {
            "kind": "read_only",
            "title": "Read-only mode.",
            "message": f"Your {facts.plan_label} ended on {day_month_year(facts.due)} and the "
            f"{facts.grace_days}-day grace period is over.",
            "action": "renew",
        }
    if facts.invoice_number and facts.due is not None and facts.balance:
        amount = cedis_short(facts.balance)
        if today > facts.due:
            until = day_month_year(facts.grace_end or facts.due)
            return {
                "kind": "overdue",
                "title": "Payment overdue.",
                "message": f"Invoice {facts.invoice_number} for {amount} was due on "
                f"{day_month_year(facts.due)}. Pay by {until} to keep full access.",
                "action": "pay",
            }
        if (facts.due - today).days <= INVOICE_LEAD_DAYS:
            return {
                "kind": "due_soon",
                "title": "Renewal coming up.",
                "message": f"Your {facts.plan_label} renews on {day_month_year(facts.due)}. "
                f"Invoice {facts.invoice_number} for {amount} is ready.",
                "action": "pay",
            }
    if (
        facts.school_status == "trial"
        and facts.trial_ends_on
        and 0 <= (facts.trial_ends_on - today).days <= INVOICE_LEAD_DAYS
    ):
        return {
            "kind": "trial_ending",
            "title": "Trial ending.",
            "message": f"Your free trial ends on {day_month_year(facts.trial_ends_on)}.",
            "action": "choose_plan",
        }
    return None


def reminder_sms(*, product: str, school: str, number: str, balance, due: date, days: int) -> str:
    when = "tomorrow" if days == 1 else f"on {day_month_year(due)}"
    return (
        f"{product}: {school}'s subscription renews {when}. Invoice {number}, "
        f"{ghs(balance)}. Pay in Settings > Subscription to keep full access."
    )

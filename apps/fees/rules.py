"""Fee rules with no database: money, building a student's invoice lines (items, discounts,
balance brought forward), families for the sibling discount, invoice status, payment checks
and payment plans. Pure Python, tested in tests/test_rules.py.

Money is Decimal, rounded to the pesewa (2 places, halves up). Never float.
"""

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

ZERO = Decimal("0.00")
CENT = Decimal("0.01")

WHO_PAYS = {
    "all": "All students",
    "family": "One per family",
    "opted_in": "Opted-in students",
    "transport": "Transport riders",
    "boarders": "Boarders",
}
METHODS = {
    "momo": "Mobile Money",
    "cash": "Cash",
    "bank": "Bank transfer",
    "card": "Card",
    "cheque": "Cheque",
}
NETWORKS = {"mtn": "MTN", "telecel": "Telecel", "airteltigo": "AirtelTigo"}
DISCOUNT_RULES = {
    "sibling": "Sibling discount",
    "staff_child": "Staff child",
    "early_payment": "Early payment",
    "manual": "Scholarship / bursary",
}
STATUSES = {
    "unpaid": "Unpaid",
    "part_paid": "Part paid",
    "paid": "Paid",
    "overdue": "Overdue",
    "cancelled": "Cancelled",
    "carried": "Carried forward",
}


def money(value) -> Decimal:
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


def cedis(value) -> str:
    """'GH₵ 1,450.00'"""
    return f"GH₵ {money(value):,.2f}"


# --- one student's bill -------------------------------------------------------------------------


@dataclass(frozen=True)
class Item:
    id: int
    name: str
    amount: Decimal
    required: bool = True
    who_pays: str = "all"
    is_tuition: bool = False


@dataclass(frozen=True)
class Reduction:
    id: int
    name: str
    kind: str  # "percent" or "fixed"
    value: Decimal
    applies_to: str = "all"  # or "tuition"


@dataclass(frozen=True)
class Line:
    description: str
    amount: Decimal
    kind: str  # item, discount, carried, late_fee, adjustment
    item_id: int | None = None
    discount_id: int | None = None


def billed_items(
    items: list[Item],
    *,
    opted: set[int],
    rides_bus: bool,
    first_in_family: bool,
    boards: bool = False,
) -> list[Item]:
    """Which items a student pays: required items for everyone; "one per family" items only
    for the eldest; optional items if they opted in (bus fees if they ride, boarding fees if
    they have a bed)."""
    chosen = []
    for item in items:
        if item.who_pays == "family" and not first_in_family:
            continue
        if item.who_pays == "transport":
            if rides_bus or item.id in opted:
                chosen.append(item)
            continue
        if item.who_pays == "boarders":
            if boards or item.id in opted:
                chosen.append(item)
            continue
        if item.who_pays == "opted_in" or not item.required:
            if item.id in opted:
                chosen.append(item)
            continue
        chosen.append(item)
    return chosen


def discount_amount(reduction: Reduction, *, billable: Decimal, tuition: Decimal) -> Decimal:
    base = tuition if reduction.applies_to == "tuition" else billable
    if reduction.kind == "percent":
        return money(base * reduction.value / 100)
    return money(min(reduction.value, base))


def bill(
    items: list[Item],
    *,
    opted: set[int] = frozenset(),
    rides_bus: bool = False,
    first_in_family: bool = True,
    boards: bool = False,
    reductions: list[Reduction] = (),
    carried: Decimal = ZERO,
) -> list[Line]:
    """The invoice lines. Discounts are each worked out on the fees (not on each other) and
    together never take the bill below zero."""
    chosen = billed_items(
        items,
        opted=set(opted),
        rides_bus=rides_bus,
        first_in_family=first_in_family,
        boards=boards,
    )
    lines = [Line(i.name, money(i.amount), "item", item_id=i.id) for i in chosen]
    billable = sum((line.amount for line in lines), ZERO)
    tuition = sum((money(i.amount) for i in chosen if i.is_tuition), ZERO)
    taken = ZERO
    for reduction in reductions:
        amount = min(
            discount_amount(reduction, billable=billable, tuition=tuition), billable - taken
        )
        if amount > ZERO:
            lines.append(Line(reduction.name, -amount, "discount", discount_id=reduction.id))
            taken += amount
    if carried > ZERO:
        lines.append(Line("Balance brought forward", money(carried), "carried"))
    return lines


def total(lines) -> Decimal:
    return money(sum((line.amount for line in lines), ZERO))


# --- families (sibling discount, one-per-family items) ------------------------------------------


def families(links: list[tuple[int, int]]) -> dict[int, int]:
    """(student, guardian) links → student → family id. Children who share any guardian are
    one family, and so are their siblings' other guardians' children (joined up)."""
    parent: dict[tuple, tuple] = {}

    def find(node):
        parent.setdefault(node, node)
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    for student, guardian in links:
        a, b = find(("s", student)), find(("g", guardian))
        if a != b:
            parent[a] = b
    groups: dict[tuple, int] = {}
    result = {}
    for student, _ in sorted(links):
        root = find(("s", student))
        result[student] = groups.setdefault(root, len(groups) + 1)
    return result


def eldest(students: list[tuple[int, date | None]], family: dict[int, int]) -> set[int]:
    """The child in each family who pays in full: the eldest (by date of birth, then by
    id). Children with no family on record are each their own family."""
    best: dict[object, tuple] = {}
    for student, born in students:
        key = family.get(student, ("alone", student))
        rank = (born or date.max, student)
        if key not in best or rank < best[key][0]:
            best[key] = (rank, student)
    return {student for _, student in best.values()}


# --- invoices and payments ----------------------------------------------------------------------


def status(
    *, total: Decimal, paid: Decimal, due_on: date | None, today: date, state: str = "issued"
) -> str:
    if state in ("cancelled", "carried"):
        return state
    balance = money(total) - money(paid)
    if balance <= ZERO:
        return "paid"
    if due_on is not None and due_on < today:
        return "overdue"
    return "part_paid" if paid > ZERO else "unpaid"


def days_late(due_on: date | None, today: date) -> int:
    if due_on is None:
        return 0
    return max(0, (today - due_on).days)


def payment_problem(amount: Decimal, *, balance: Decimal, allow_part: bool) -> str | None:
    if amount <= ZERO:
        return "Enter an amount above zero."
    if amount > balance:
        return f"That's more than the balance ({cedis(balance)})."
    if not allow_part and amount != balance:
        return f"This fee structure needs the full balance ({cedis(balance)}) in one payment."
    return None


def early_discount(
    balance: Decimal, *, rate: Decimal, until: date | None, paid_on: date
) -> Decimal:
    """ "5% before 15 Jan": off the balance when the rest is paid in full by then."""
    if until is None or paid_on > until:
        return ZERO
    return money(balance * rate / 100)


@dataclass
class Instalment:
    due_on: date
    amount: Decimal


def plan_problems(
    instalments: list[Instalment], *, balance: Decimal, max_count: int | None, today: date
) -> list[str]:
    problems = []
    if not instalments:
        problems.append("Add at least one instalment.")
    if max_count and len(instalments) > max_count:
        problems.append(f"This fee structure allows up to {max_count} instalments.")
    if any(i.amount <= ZERO for i in instalments):
        problems.append("Each instalment needs an amount above zero.")
    if any(i.due_on < today for i in instalments):
        problems.append("Instalments can't be due in the past.")
    dates = [i.due_on for i in instalments]
    if dates != sorted(dates) or len(set(dates)) != len(dates):
        problems.append("Put the instalments in date order, one per date.")
    if instalments and money(sum((i.amount for i in instalments), ZERO)) != money(balance):
        problems.append(f"The instalments must add up to the balance ({cedis(balance)}).")
    return problems


def ghs(value) -> str:
    """'GHS 1,450.00': how amounts appear in SMS (the cedi sign isn't a plain SMS character)."""
    return f"GHS {money(value):,.2f}"

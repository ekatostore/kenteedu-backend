"""Pure rules: no database."""

from datetime import date
from decimal import Decimal as D

from apps.fees import rules
from apps.fees.rules import Instalment, Item, Reduction

JHS = [
    Item(1, "Tuition", D("1250"), is_tuition=True),
    Item(2, "ICT & computing", D("150")),
    Item(3, "PTA levy", D("50"), who_pays="family"),
    Item(4, "Feeding", D("400"), required=False, who_pays="opted_in"),
    Item(5, "School bus", D("350"), required=False, who_pays="transport"),
]


def test_required_total_matches_the_fee_structure_screen():
    lines = rules.bill(JHS)
    assert rules.total(lines) == D("1450.00")  # "Required total per student: GH₵ 1,450.00"


def test_optional_items_need_an_opt_in_and_family_items_go_to_the_eldest():
    lines = rules.bill(JHS, opted={4}, rides_bus=True, first_in_family=False)
    assert [line.description for line in lines] == [
        "Tuition",
        "ICT & computing",
        "Feeding",
        "School bus",
    ]
    assert rules.total(lines) == D("2150.00")


def test_discounts_are_on_the_fees_not_on_each_other_and_never_below_zero():
    sibling = Reduction(10, "Sibling discount", "percent", D("10"))
    half_tuition = Reduction(11, "Staff child", "percent", D("50"), "tuition")
    lines = rules.bill(JHS, reductions=[sibling, half_tuition])
    assert [(line.description, line.amount) for line in lines if line.kind == "discount"] == [
        ("Sibling discount", D("-145.00")),
        ("Staff child", D("-625.00")),
    ]
    assert rules.total(lines) == D("680.00")
    full = Reduction(12, "Academic scholarship", "percent", D("100"), "tuition")
    bursary = Reduction(13, "Sports bursary", "fixed", D("500"))
    capped = rules.bill(JHS, reductions=[full, bursary])
    assert rules.total(capped) == D("0.00")  # 1,450 - 1,250 - 200 (not 500)


def test_balance_brought_forward_and_rounding():
    lines = rules.bill([Item(1, "Tuition", D("1000.005"))], carried=D("450"))
    assert lines[0].amount == D("1000.01") and lines[-1].kind == "carried"
    assert rules.total(lines) == D("1450.01")
    assert rules.cedis(D("1450")) == "GH₵ 1,450.00"


def test_families_join_children_who_share_any_guardian():
    # Efua and Kofi share mum (1); Kofi and Ama share dad (2); Yaw is alone.
    links = [(101, 1), (102, 1), (102, 2), (103, 2), (104, 3)]
    family = rules.families(links)
    assert family[101] == family[102] == family[103] != family[104]
    born = [
        (101, date(2014, 3, 1)),
        (102, date(2012, 5, 9)),
        (103, date(2016, 1, 1)),
        (104, date(2015, 1, 1)),
        (105, None),
    ]
    assert rules.eldest(born, family) == {102, 104, 105}


def test_invoice_status():
    today = date(2026, 12, 10)
    due = date(2026, 12, 4)
    assert rules.status(total=D("1650"), paid=D("1650"), due_on=due, today=today) == "paid"
    assert rules.status(total=D("1650"), paid=D("600"), due_on=due, today=today) == "overdue"
    assert (
        rules.status(total=D("1650"), paid=D("600"), due_on=date(2026, 12, 20), today=today)
        == "part_paid"
    )
    assert rules.status(total=D("1350"), paid=D("0"), due_on=None, today=today) == "unpaid"
    assert (
        rules.status(total=D("1"), paid=D("0"), due_on=due, today=today, state="cancelled")
        == "cancelled"
    )
    assert rules.days_late(due, today) == 6 and rules.days_late(due, date(2026, 12, 1)) == 0


def test_payment_checks_and_early_payment():
    assert rules.payment_problem(D("450"), balance=D("450"), allow_part=False) is None
    assert "more than the balance" in rules.payment_problem(
        D("451"), balance=D("450"), allow_part=True
    )
    assert "full balance" in rules.payment_problem(D("100"), balance=D("450"), allow_part=False)
    assert rules.payment_problem(D("0"), balance=D("450"), allow_part=True)
    assert rules.early_discount(
        D("1450"), rate=D("5"), until=date(2027, 1, 15), paid_on=date(2027, 1, 10)
    ) == D("72.50")
    assert rules.early_discount(
        D("1450"), rate=D("5"), until=date(2027, 1, 15), paid_on=date(2027, 1, 16)
    ) == D("0.00")


def test_payment_plans():
    today = date(2026, 12, 1)
    good = [Instalment(date(2026, 12, 15), D("500")), Instalment(date(2027, 1, 15), D("550"))]
    assert rules.plan_problems(good, balance=D("1050"), max_count=3, today=today) == []
    too_many = [*good, Instalment(date(2027, 2, 1), D("1")), Instalment(date(2027, 3, 1), D("1"))]
    assert (
        "up to 3" in rules.plan_problems(too_many, balance=D("1052"), max_count=3, today=today)[0]
    )
    short = rules.plan_problems(good, balance=D("1100"), max_count=None, today=today)
    assert short == ["The instalments must add up to the balance (GH₵ 1,100.00)."]

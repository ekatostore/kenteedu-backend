"""Billing rules with no database, checked against the numbers on the designs (02/07,
02/08, 02/14, 09/07–09/09)."""

from datetime import date, timedelta
from decimal import Decimal

from apps.billing import rules

TERMS = [
    rules.TermDates("2026/27", 1, "Term 1", date(2026, 9, 8), date(2026, 12, 18)),
    rules.TermDates("2026/27", 2, "Term 2", date(2027, 1, 12), date(2027, 4, 9)),
    rules.TermDates("2026/27", 3, "Term 3", date(2027, 4, 27), date(2027, 7, 23)),
    rules.TermDates("2027/28", 1, "Term 1", date(2027, 9, 7), date(2027, 12, 17)),
]


def test_money_formats():
    assert rules.cedis("9600") == "GH₵ 9,600.00"
    assert rules.cedis_short("31200.00") == "GH₵ 31,200"
    assert rules.cedis_short("25.5") == "GH₵ 25.50"
    assert rules.ghs(81120) == "GHS 81,120.00"
    assert rules.pesewas("9600.00") == 960_000
    assert rules.from_pesewas(960_050) == Decimal("9600.50")
    assert rules.day_month_year(date(2026, 12, 18)) == "18 Dec 2026"
    assert rules.short_year("2026/2027") == "2026/27"
    assert rules.short_year("2026/27") == "2026/27"


def test_term_plan_period_runs_from_the_day_after_renewal_to_the_next_term_end():
    period = rules.next_period("term", TERMS, after=date(2026, 12, 18))
    assert period.starts_on == date(2026, 12, 19)  # "Start of new period 12/19/2026" (09/08)
    assert period.ends_on == date(2027, 4, 9)
    assert period.label == "Term 2 · 2026/27"
    assert period.terms == 1 and not period.estimated and not period.includes_year_start


def test_yearly_plan_covers_three_terms_even_across_years():
    switch = rules.next_period("year", TERMS, after=date(2026, 12, 18))
    assert switch.ends_on == date(2027, 12, 17)
    assert switch.label == "Term 2 2026/27 – Term 1 2027/28"
    assert switch.terms == 3 and switch.includes_year_start

    whole_year = rules.next_period("year", TERMS, after=date(2026, 8, 31))
    assert whole_year.starts_on == date(2026, 9, 1)
    assert whole_year.ends_on == date(2027, 7, 23)
    assert whole_year.label == "2026/27"


def test_periods_are_estimated_until_the_school_sets_up_its_terms():
    period = rules.next_period("year", TERMS, after=date(2027, 7, 23))
    assert period.estimated
    assert period.ends_on == date(2027, 7, 24) + timedelta(days=364)
    term = rules.next_period("term", [], after=date(2027, 7, 23))
    assert term.estimated and term.label == "Next term"
    assert (term.ends_on - term.starts_on).days == rules.FALLBACK_TERM_DAYS - 1


def test_a_trial_ending_mid_term_pays_for_that_term():
    period = rules.next_period("term", TERMS, after=date(2026, 10, 1))
    assert period.starts_on == date(2026, 10, 2)
    assert period.ends_on == date(2026, 12, 18)
    assert period.label == "Term 1 · 2026/27"


def test_invoice_dates_reminders_and_grace():
    period = rules.next_period("term", TERMS, after=date(2026, 12, 18))
    assert rules.issue_on(period) == date(2026, 12, 4)  # 14 days before renewal
    due = rules.due_on(period, date(2026, 12, 4))
    assert due == date(2026, 12, 18)  # the renewal date
    assert rules.grace_ends_on(due, 14) == date(2027, 1, 1)
    # Issued late (a new school): due the day it's issued.
    assert rules.due_on(period, date(2026, 12, 20)) == date(2026, 12, 20)


def test_reminders_14_7_and_1_days_before_renewal():
    due, issued = date(2026, 12, 18), date(2026, 12, 4)

    def on(day, sent=()):
        return rules.reminder_due(due=due, issued_on=issued, today=day, sent=sent)

    assert on(date(2026, 12, 4)) is None  # the invoice email itself
    assert on(date(2026, 12, 10)) is None
    assert on(date(2026, 12, 11)) == 7
    assert on(date(2026, 12, 12), sent=[7]) is None
    assert on(date(2026, 12, 17), sent=[7]) == 1
    assert on(date(2026, 12, 17)) == 1  # a missed day: only the latest goes out
    assert on(date(2026, 12, 19)) is None  # after the due date: grace, not reminders
    # Issued earlier than 14 days before: the 14-day reminder goes too.
    assert (
        rules.reminder_due(due=due, issued_on=date(2026, 11, 30), today=date(2026, 12, 4), sent=())
        == 14
    )


def test_term_and_yearly_bills_match_the_designs():
    term = rules.build_bill(
        plan_label="Term plan",
        price_per_student=25,
        students=1248,
        period_label="Term 1 2026/27",
        counted_on=date(2026, 9, 8),
        minimum=2500,
    )
    assert term.total == Decimal("31200.00")
    assert term.lines[0].description == ("Term plan — Term 1 2026/27 (students enrolled on 8 Sep)")
    yearly = rules.build_bill(
        plan_label="Yearly plan",
        price_per_student=65,
        students=1248,
        period_label="2027/28",
        counted_on=date(2026, 12, 4),
        minimum=2500,
    )
    assert yearly.total == Decimal("81120.00")
    assert rules.yearly_saving(25, 65, 1248) == Decimal("12480.00")  # "You save GH₵ 12,480"
    assert rules.savings_percent(25, 65) == 13  # "saves 13%"


def test_minimum_charge_discount_addons_tax_and_credit():
    bill = rules.build_bill(
        plan_label="Term plan",
        price_per_student=25,
        students=50,
        period_label="Term 2",
        counted_on=date(2027, 1, 12),
        minimum=2500,
        discount_percent=10,
        discount_label="Early adopter",
        addons=[rules.AddOnCharge("Extra storage · 50 GB", 1, Decimal("120"))],
        tax_lines=[("VAT", Decimal("15"))],
        credit=Decimal("100"),
        credit_label="Credit for unused Term plan",
    )
    kinds = [line.kind for line in bill.lines]
    assert kinds == ["plan", "discount", "addon", "minimum", "tax", "credit"]
    # 1,250 - 125 + 120 = 1,245 → topped up to 2,500; VAT 375; less 100 credit.
    assert bill.subtotal == Decimal("2500.00")
    assert bill.tax == Decimal("375.00")
    assert bill.total == Decimal("2775.00")
    assert bill.lines[-2].description == "VAT (15%)"

    covered = rules.build_bill(
        plan_label="Term plan",
        price_per_student=25,
        students=200,
        period_label="Term 2",
        counted_on=date(2027, 1, 12),
        credit=Decimal("99999"),
    )
    assert covered.total == 0 and covered.credit == Decimal("5000.00")


def test_add_on_quantities_follow_the_period():
    term = rules.next_period("term", TERMS, after=date(2026, 12, 18))
    year = rules.next_period("year", TERMS, after=date(2026, 8, 31))
    assert rules.addon_quantity("term", term, 1) == 1
    assert rules.addon_quantity("term", year, 1) == 3
    assert rules.addon_quantity("year", term, 1) == 0  # Term 2: not the start of a year
    assert rules.addon_quantity("year", year, 1) == 1
    assert rules.addon_quantity("once", term, 2) == 2
    assert rules.addon_price(120, "term", is_minimum=False) == "GH₵ 120 / term"
    assert rules.addon_price(1500, "once", is_minimum=True) == "From GH₵ 1,500"


def test_custom_bill():
    bill = rules.custom_bill(
        [("Data migration from old system", 1, Decimal("1500")), ("Nothing", 0, Decimal("5"))]
    )
    assert bill.total == Decimal("1500.00") and len(bill.lines) == 1


def test_invoice_statuses():
    today = date(2026, 10, 20)

    def status(**kw):
        base = {
            "voided": False,
            "trial": False,
            "total": 9600,
            "paid": 0,
            "due": date(2026, 9, 22),
            "today": today,
        }
        return rules.invoice_status(**(base | kw))

    assert status(school_held="read_only") == "overdue_read_only"
    assert status() == "overdue"
    assert status(paid=9600) == "paid"
    assert status(due=date(2026, 11, 1)) == "sent"
    assert status(due=date(2026, 11, 1), paid=100) == "part_paid"
    assert status(trial=True, total=0) == "trial"
    assert status(voided=True) == "void"
    assert rules.overdue_label("overdue_read_only", date(2026, 9, 22), today) == "Overdue · 28 days"
    assert rules.renewal_status(None) == "due_soon"
    assert rules.renewal_status("sent") == "invoice_sent"
    assert rules.renewal_status("overdue_read_only") == "overdue"


def test_plan_cards_match_09_07():
    term = rules.plan_features(per="term", free_sms=10_000, grace_days=14, includes_optional=True)
    assert term == [
        "Pay term by term",
        "All core modules",
        "Optional modules your plan allows",
        "10,000 SMS credits per term",
    ]
    yearly = rules.plan_features(
        per="year", free_sms=30_000, grace_days=30, includes_optional=True, term_price=25, price=65
    )
    assert yearly == [
        "Save GH₵ 10 per student (13%)",
        "All core modules",
        "30,000 SMS credits per year",
        "30-day grace period",
    ]
    assert rules.cycle_blurb("year", saving=13) == (
        "Billed once at the start of the academic year · saves 13%"
    )


def test_students_cannot_be_billed_below_todays_enrolment():
    assert rules.students_problem(1248, 1248) is None
    assert "1,248 active students" in rules.students_problem(1000, 1248)


def _facts(**kw):
    base = {
        "plan_label": "Term plan",
        "school_status": "active",
        "trial_ends_on": None,
        "invoice_number": "KE-2026-0315",
        "balance": Decimal("31200"),
        "due": date(2026, 12, 18),
        "grace_end": date(2027, 1, 1),
        "grace_days": 14,
    }
    return rules.NoticeFacts(**(base | kw))


def test_banner_wording():
    read_only = rules.notice(_facts(school_status="read_only"), date(2027, 1, 5))
    assert read_only["message"] == (
        "Your Term plan ended on 18 Dec 2026 and the 14-day grace period is over."
    )  # 09/09
    overdue = rules.notice(_facts(), date(2026, 12, 20))
    assert overdue["kind"] == "overdue" and "Pay by 1 Jan 2027" in overdue["message"]
    soon = rules.notice(_facts(), date(2026, 12, 10))
    assert soon["kind"] == "due_soon" and "GH₵ 31,200" in soon["message"]
    assert rules.notice(_facts(), date(2026, 11, 1)) is None
    trial = rules.notice(
        _facts(
            school_status="trial",
            invoice_number=None,
            balance=None,
            due=None,
            trial_ends_on=date(2026, 12, 7),
        ),
        date(2026, 12, 1),
    )
    assert trial["kind"] == "trial_ending"


def test_reminder_sms_is_plain_text():
    text = rules.reminder_sms(
        product="KenteEdu",
        school="Northbridge Academy",
        number="KE-2026-0315",
        balance=9600,
        due=date(2026, 12, 18),
        days=1,
    )
    assert "renews tomorrow" in text and "GHS 9,600.00" in text and "₵" not in text

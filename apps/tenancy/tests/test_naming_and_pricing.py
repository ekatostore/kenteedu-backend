from datetime import date

import pytest

from apps.tenancy import pricing, statuses
from apps.tenancy.naming import (
    InvalidName,
    check_database_name,
    connection_alias,
    database_name_for,
    restored_name,
    tenant_code,
)


def test_database_names():
    assert database_name_for("northbridge") == "tenant_northbridge"
    assert database_name_for("tema-hills") == "tenant_tema_hills"


@pytest.mark.parametrize("slug", ["admin", "a", "Bad!", "x;drop", "-lead"])
def test_bad_addresses_never_become_database_names(slug):
    with pytest.raises(InvalidName):
        database_name_for(slug)


@pytest.mark.parametrize(
    "name", ["tenant_x", "tenant_a;b", "postgres", "tenant_UPPER", 'tenant_a"b']
)
def test_database_name_check(name):
    with pytest.raises(InvalidName):
        check_database_name(name)


def test_aliases_and_codes():
    assert connection_alias(7) == "school_7"
    assert tenant_code(7) == "tn_0007"
    assert tenant_code(12345) == "tn_12345"


def test_first_invoice_matches_the_design():
    term = pricing.DEFAULT_PLANS[0]
    invoice = pricing.first_invoice(
        term, students=650, discount="none", issued_on=date(2026, 12, 14)
    )
    assert invoice["total"] == 16_250
    assert invoice["sentence"] == (
        "650 students × GH₵ 25 = GH₵ 16,250 for Term 1, issued on 14 Dec 2026."
    )


def test_discounts():
    yearly = pricing.DEFAULT_PLANS[1]
    invoice = pricing.first_invoice(
        yearly, students=100, discount="sister_school", issued_on=date(2027, 1, 5)
    )
    assert invoice["gross"] == 6_500 and invoice["total"] == 5_525
    assert "after the 15% discount for the year" in invoice["sentence"]


def test_statuses():
    assert {"trial", "active", "read_only"} == statuses.SERVABLE
    assert statuses.SUSPENDED not in statuses.SERVABLE
    assert statuses.label("read_only") == "Read-only"


def test_restored_database_names():
    assert restored_name("tema-hills", 3) == "tenant_tema_hills_r3"
    assert restored_name("a" * 40, 9999).endswith("_r9999")  # still a valid name
    with pytest.raises(InvalidName):
        restored_name("tema-hills", 0)

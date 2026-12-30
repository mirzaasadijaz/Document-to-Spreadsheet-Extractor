import datetime as dt
from decimal import Decimal

import pytest
from conftest import raw_invoice
from pydantic import ValidationError

from docextract.models import Invoice, RawInvoice, RawTax
from docextract.normalize import normalize, parse_currency, parse_date, parse_number, parse_quantity


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("1,234.50", "1234.50"), ("1.234,50", "1234.50"), ("$ 1,287.00", "1287.00"), ("1 234,50 €", "1234.50"),
        ("1'234.50", "1234.50"), ("₹ 1,24,500.00", "124500.00"), ("(45.10)", "-45.10"), ("-£623.00", "-623.00"),
        ("12.50-", "-12.50"), ("¥126,060", "126060"), ("SGD 1,008.44", "1008.44"), ("0.5", "0.5"), ("1.234.567", "1234567"),
    ],
)  # fmt: skip
def test_numbers(text, value):
    assert parse_number(text) == (Decimal(value), False)


@pytest.mark.parametrize("text", ["12O.50", "abc", "1,2,3", "12.34.5", "19%", "1.5e9", "NaN", "--"])
def test_not_numbers(text):
    assert parse_number(text)[0] is None


def test_lone_dot_with_three_digits_depends_on_the_document():
    assert parse_number("1.500") == (Decimal("1.500"), True)
    assert parse_number("1.500", mark=",") == (Decimal("1500"), False)


def test_quantity_units():
    assert parse_quantity("12.5 hrs")[0] == Decimal("12.5")


@pytest.mark.parametrize(
    "text",
    [
        "2026-04-03",
        "3 April 2026",
        "April 3, 2026",
        "03-Apr-2026",
        "03.04.2026",
        "3rd Apr 2026",
        "Fri, 3 April 2026",
        "3 avril 2026",
        "2026/04/03",
    ],
)
def test_dates(text):
    assert parse_date(text) == (dt.date(2026, 4, 3), False)


def test_ambiguous_date_is_flagged_and_uses_other_dates_first():
    assert parse_date("03/04/2026") == (dt.date(2026, 4, 3), True)
    assert parse_date("03/04/2026", day_first=False) == (dt.date(2026, 3, 4), False)
    invoice, issues = normalize(raw_invoice(invoice_date="03/04/2026", due_date="25/04/2026"))
    assert invoice.invoice_date == dt.date(2026, 4, 3)
    assert not issues
    _, issues = normalize(raw_invoice(invoice_date="03/04/2026", due_date="05/04/2026", currency="GBP"))
    assert {i.code for i in issues} == {"AMBIGUOUS_DATE"}


@pytest.mark.parametrize("text", ["31/02/2026", "soon", "2026-13-01"])
def test_impossible_dates(text):
    assert parse_date(text)[0] is None


def test_currency():
    assert parse_currency("Euro EUR") == ("EUR", False)
    assert parse_currency("$1.00") == ("USD", True)
    assert parse_currency("CA$") == ("CAD", False)
    assert parse_currency("???") == (None, False)


def test_missing_values_stay_null():
    empty = RawInvoice(**(dict.fromkeys(RawInvoice.model_fields) | {"taxes": [], "tax_inclusive": False, "line_items": []}))
    invoice, issues = normalize(empty)
    assert issues == []
    assert all(getattr(invoice, f) is None for f in Invoice.model_fields if f not in ("tax_inclusive", "line_items"))


def test_unreadable_values_are_reported_not_guessed():
    invoice, issues = normalize(raw_invoice(total_amount="11O.OO", invoice_date="soon"))
    assert invoice.total_amount is None and invoice.invoice_date is None
    assert {i.code for i in issues} == {"UNREADABLE_NUMBER", "UNREADABLE_DATE"}


def test_split_taxes_are_added_and_rates_combined_only_on_one_base():
    same_base = [RawTax(label="CGST", rate="2.5%", amount="4,527.75"), RawTax(label="SGST", rate="2.5%", amount="4,527.75")]
    invoice, _ = normalize(raw_invoice(taxes=same_base))
    assert (invoice.tax, invoice.tax_rate) == (Decimal("9055.50"), Decimal("5.0"))
    other_base = [RawTax(label="VAT", rate="5%", amount="31.50"), RawTax(label="VAT", rate="20%", amount="192.00")]
    invoice, _ = normalize(raw_invoice(taxes=other_base))
    assert (invoice.tax, invoice.tax_rate) == (Decimal("223.50"), None)


def test_schema_rejects_bad_records():
    for bad in (
        {"total_amount": "NaN"}, {"total_amount": "1e20"}, {"currency": "DOLLARS"}, {"invoice_date": "03/04/2026"},
        {"unknown": 1}, {"supplier_name": "x" * 501}, {"line_items": [{"price": 1}]},
    ):  # fmt: skip
        with pytest.raises(ValidationError):
            Invoice(**bad)
    with pytest.raises(ValidationError):
        RawInvoice(invoice_number="only this")
    assert Invoice(currency="usd", supplier_name="  ", total_amount="").model_dump(exclude_none=True) == {
        "currency": "USD", "tax_inclusive": False, "line_items": [],
    }  # fmt: skip

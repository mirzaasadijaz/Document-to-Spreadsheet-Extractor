import datetime as dt

import pytest
from conftest import raw_invoice

from docextract.models import Invoice, RawTax
from docextract.normalize import normalize
from docextract.validation import Known, all_issues, duplicates, validate

TODAY = dt.date(2026, 12, 1)


def invoice(**changes) -> Invoice:
    base = normalize(raw_invoice())[0]
    return Invoice.model_validate(base.model_dump() | changes)


def codes(inv, *severities) -> set[str]:
    return {i.code for i in validate(inv, TODAY) if not severities or i.severity in severities}


def test_consistent_invoice_has_no_issues():
    assert codes(invoice()) == set()


@pytest.mark.parametrize("field", ["invoice_number", "supplier_name", "invoice_date", "currency", "total_amount"])
def test_each_required_field(field):
    found = [i for i in validate(invoice(**{field: None}), TODAY) if i.code == "MISSING_REQUIRED"]
    assert [(i.field, i.severity) for i in found] == [(field, "error")]


def test_missing_optional_fields_are_information_only():
    inv = invoice(due_date=None, customer_name=None, supplier_address=None)
    assert codes(inv, "error", "warning") == set()
    assert codes(inv, "info") == {"MISSING_OPTIONAL"}


def test_wrong_line_total():
    inv = invoice(
        line_items=[{"description": "W", "quantity": 4, "unit_price": "25", "line_total": "99"}],
        subtotal="99",
        tax="9.90",
        total_amount="108.90",
    )
    issue = next(i for i in validate(inv, TODAY) if i.code == "LINE_TOTAL_MISMATCH")
    assert (issue.field, issue.expected, issue.found) == ("line_items.0.line_total", "100.00", "99.00")
    assert codes(inv) == {"LINE_TOTAL_MISMATCH"}


def test_wrong_subtotal_tax_and_total():
    assert "SUBTOTAL_MISMATCH" in codes(invoice(subtotal="90"))
    assert codes(invoice(tax="12", total_amount="112")) == {"TAX_MISMATCH"}
    assert codes(invoice(total_amount="111")) == {"TOTAL_MISMATCH"}


def test_one_cent_of_rounding_is_accepted():
    assert codes(invoice(tax="10.01", total_amount="110.01")) == set()


def test_total_is_checked_against_lines_when_there_is_no_subtotal():
    assert "TOTAL_MISMATCH" in codes(invoice(subtotal=None, total_amount="500"))


def test_discount_and_shipping():
    assert codes(invoice(discount="10", tax="9", shipping="5", total_amount="104")) == set()
    assert "DISCOUNT_TOO_LARGE" in codes(invoice(discount="500"))


def test_tax_inclusive_prices():
    inv = invoice(subtotal="110", tax="10", total_amount="110", tax_inclusive=True,
                  line_items=[{"description": "W", "quantity": 1, "unit_price": 110, "line_total": 110}])  # fmt: skip
    assert codes(inv) == set()


def test_dates():
    assert codes(invoice(due_date="2026-03-01")) == {"DUE_BEFORE_INVOICE"}
    assert codes(invoice(invoice_date="2027-06-01", due_date=None), "warning") == {"FUTURE_DATE"}


def test_negative_total_is_flagged():
    assert "NEGATIVE_AMOUNT" in codes(invoice(total_amount="-110"))


def test_duplicates():
    known = [Known("a", "first.pdf", "hash-a", invoice())]

    def dup(inv, sha="hash-b"):
        return [i.code for i in duplicates(inv, sha, known)]

    assert dup(invoice(supplier_name="ACME  TEST, LTD", invoice_number="t 1")) == ["DUPLICATE_INVOICE"]
    assert dup(invoice(invoice_number="T-2")) == ["POSSIBLE_DUPLICATE"]
    assert dup(invoice(), "hash-a") == ["DUPLICATE_FILE"]
    assert dup(invoice(supplier_name="Someone Else")) == []
    assert dup(invoice(invoice_number=None, supplier_name=None)) == []


def test_extraction_issue_clears_after_the_field_is_corrected():
    raw = raw_invoice(taxes=[RawTax(label="Tax", rate=None, amount="10.00")], total_amount="1lO.OO")
    original, issues = normalize(raw)
    before = {i.code for i in all_issues(original, original, issues, today=TODAY)}
    assert before == {"UNREADABLE_NUMBER"}  # not also reported as missing
    fixed = Invoice.model_validate(original.model_dump() | {"total_amount": "110.00"})
    assert all_issues(fixed, original, issues, today=TODAY) == []

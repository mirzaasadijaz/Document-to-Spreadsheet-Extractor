"""The reference data must be true to the PDFs it describes."""

import json
import re
from decimal import Decimal

import pymupdf
import pytest

from docextract.config import PROJECT_ROOT
from docextract.models import Invoice
from docextract.validation import validate

REFERENCES = sorted((PROJECT_ROOT / "samples/reference").glob("*.json"))


def squash(text):
    return re.sub(r"[\W_]+", "", text).casefold()


def number_forms(value: str, page_text: str) -> bool:
    digits = re.sub(r"\D", "", f"{Decimal(value):.2f}")
    return digits in page_text or str(int(Decimal(value))) in page_text


@pytest.mark.parametrize("path", REFERENCES, ids=lambda p: p.stem)
def test_reference_matches_the_pdf(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    with pymupdf.open(PROJECT_ROOT / "samples" / data["file"]) as doc:
        text = squash("".join(page.get_text() for page in doc))
    invoice = data["invoice"]
    for field in ("invoice_number", "supplier_name", "customer_name"):
        if invoice[field]:
            assert squash(invoice[field]) in text, field
    for part in (invoice["supplier_address"] or "").split(","):
        assert squash(part) in text
    for field in ("subtotal", "discount", "shipping", "total_amount"):
        if invoice[field]:
            assert number_forms(invoice[field], text), field
    for item in invoice["line_items"]:
        assert squash(item["description"]) in text
        assert number_forms(item["line_total"], text)


@pytest.mark.parametrize("path", REFERENCES, ids=lambda p: p.stem)
def test_expected_issues_follow_from_the_reference(path):
    """Arithmetic and date problems are really in the documents, and nowhere else."""
    import datetime as dt

    data = json.loads(path.read_text(encoding="utf-8"))
    found = {i.code for i in validate(Invoice(**data["invoice"]), dt.date(2026, 12, 31)) if i.severity != "info"}
    from_reading = {"CURRENCY_ASSUMED", "AMBIGUOUS_DATE", "SUSPICIOUS_TEXT", "DUPLICATE_INVOICE"}
    assert found == set(data["expected_issues"]) - from_reading

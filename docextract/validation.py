"""Deterministic checks on a normalised invoice. No AI is involved here."""

from __future__ import annotations

import datetime as dt
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

from .models import LINE_FIELDS, Invoice, Issue, field_value
from .normalize import NO_DECIMALS

REQUIRED = {
    "invoice_number": "Invoice number",
    "supplier_name": "Supplier name",
    "invoice_date": "Invoice date",
    "currency": "Currency",
    "total_amount": "Total amount",
}
OPTIONAL = {
    "supplier_address": "Supplier address",
    "customer_name": "Customer name",
    "due_date": "Due date",
    "subtotal": "Subtotal",
}


@dataclass(frozen=True)
class Known:
    """The parts of an earlier record that duplicate detection compares."""

    id: str
    filename: str
    sha256: str
    invoice: Invoice


def key(text: str | None) -> str:
    folded = unicodedata.normalize("NFKD", text or "").casefold()
    return re.sub(r"[\W_]+", "", folded)


def money(value: Decimal, currency: str | None) -> str:
    places = 0 if currency in NO_DECIMALS and value == value.to_integral_value() else 2
    return f"{value:,.{places}f}"


def duplicates(invoice: Invoice, sha256: str, earlier: Iterable[Known]) -> list[Issue]:
    number, supplier = key(invoice.invoice_number), key(invoice.supplier_name)
    issues = []
    for other in earlier:
        theirs = other.invoice
        same_supplier = bool(supplier) and supplier == key(theirs.supplier_name)
        if sha256 and sha256 == other.sha256:
            message = f"This is the same file as “{other.filename}”."
            code, severity = "DUPLICATE_FILE", "error"
        elif same_supplier and number and number == key(theirs.invoice_number):
            message = f"{invoice.supplier_name} invoice {invoice.invoice_number} was already added in “{other.filename}”."
            code, severity = "DUPLICATE_INVOICE", "error"
        elif (
            same_supplier
            and invoice.total_amount is not None
            and invoice.total_amount == theirs.total_amount
            and invoice.invoice_date is not None
            and invoice.invoice_date == theirs.invoice_date
        ):
            message = f"Same supplier, date and total as “{other.filename}”, but another invoice number."
            code, severity = "POSSIBLE_DUPLICATE", "warning"
        else:
            continue
        issues.append(Issue(code=code, severity=severity, field="invoice_number", message=message, related_id=other.id))
    return issues


def validate(invoice: Invoice, today: dt.date | None = None) -> list[Issue]:
    today = today or dt.date.today()
    issues: list[Issue] = []
    currency = invoice.currency

    def add(code, severity, field, message, expected=None, found=None):
        issues.append(
            Issue(
                code=code, severity=severity, field=field, message=message,
                expected=money(expected, currency) if isinstance(expected, Decimal) else expected,
                found=money(found, currency) if isinstance(found, Decimal) else found,
            )
        )  # fmt: skip

    # ---- required and optional fields
    for field, label in REQUIRED.items():
        if getattr(invoice, field) is None:
            add("MISSING_REQUIRED", "error", field, f"{label} is missing.")
    for field, label in OPTIONAL.items():
        if getattr(invoice, field) is None:
            add("MISSING_OPTIONAL", "info", field, f"{label} was not found on the document.")
    if not invoice.line_items:
        add("NO_LINE_ITEMS", "warning", "line_items", "No line items were found.")

    # ---- dates
    if invoice.invoice_date and invoice.due_date and invoice.due_date < invoice.invoice_date:
        add("DUE_BEFORE_INVOICE", "warning", "due_date", "The due date is before the invoice date.",
            f"on or after {invoice.invoice_date}", str(invoice.due_date))  # fmt: skip
    if invoice.invoice_date and invoice.invoice_date > today + dt.timedelta(days=1):
        add("FUTURE_DATE", "warning", "invoice_date", "The invoice date is in the future.", found=str(invoice.invoice_date))
    if invoice.invoice_date and invoice.invoice_date.year < 2000:
        add("OLD_DATE", "warning", "invoice_date", "The invoice date is before the year 2000.", found=str(invoice.invoice_date))

    # ---- arithmetic
    unit = Decimal(1) if currency in NO_DECIMALS else Decimal("0.01")
    cent = unit  # one unit of rounding difference is accepted per printed amount
    for field in ("total_amount", "subtotal", "tax", "shipping"):
        value = getattr(invoice, field)
        if value is not None and value < 0:
            add("NEGATIVE_AMOUNT", "warning", field, "This amount is negative. It may be a credit note.", found=value)

    for n, item in enumerate(invoice.line_items):
        path = f"line_items.{n}"
        for name in LINE_FIELDS:
            if getattr(item, name) is None:
                add("LINE_INCOMPLETE", "warning", f"{path}.{name}", f"Line {n + 1} has no {name.replace('_', ' ')}.")
        if None not in (item.quantity, item.unit_price, item.line_total):
            expected = (item.quantity * item.unit_price).quantize(unit)
            if abs(expected - item.line_total) > cent:
                add("LINE_TOTAL_MISMATCH", "error", f"{path}.line_total",
                    f"Line {n + 1}: quantity × unit price does not equal the line total.", expected, item.line_total)  # fmt: skip

    totals = [i.line_total for i in invoice.line_items]
    lines_sum = sum(totals, Decimal(0)) if totals and None not in totals else None
    if lines_sum is not None and invoice.subtotal is not None:
        # With tax-inclusive prices the lines may add up to the gross amount.
        gross = invoice.subtotal + (invoice.tax or 0) if invoice.tax_inclusive else invoice.subtotal
        if min(abs(lines_sum - invoice.subtotal), abs(lines_sum - gross)) > cent:
            add("SUBTOTAL_MISMATCH", "error", "subtotal", "The line totals do not add up to the subtotal.", lines_sum, invoice.subtotal)

    base = invoice.subtotal if invoice.subtotal is not None else lines_sum
    if base is None:
        return issues
    discount, tax, shipping = (v or Decimal(0) for v in (invoice.discount, invoice.tax, invoice.shipping))
    if discount > base > 0:
        add("DISCOUNT_TOO_LARGE", "error", "discount", "The discount is larger than the subtotal.", found=discount)
    net = base - discount

    if invoice.tax_rate is not None and invoice.tax is None and invoice.tax_rate > 0:
        add("TAX_MISSING", "warning", "tax", "A tax rate is given but no tax amount.")
    if invoice.tax_rate is not None and invoice.tax is not None:
        rate = invoice.tax_rate / 100
        if invoice.tax_inclusive:
            candidates = [net * rate / (1 + rate), (net + shipping) * rate / (1 + rate), net * rate]
        else:  # some suppliers also tax shipping, and some tax before the discount
            candidates = [net * rate, (net + shipping) * rate, base * rate]
        if min(abs(c - tax) for c in candidates) > 2 * cent:
            add("TAX_MISMATCH", "error", "tax", f"The tax does not match the {invoice.tax_rate.normalize():f}% rate.",
                candidates[0].quantize(unit), tax)  # fmt: skip

    if invoice.total_amount is not None:
        expected = [net + tax + shipping]
        if invoice.tax_inclusive:
            expected.insert(0, net + shipping)
        if min(abs(e - invoice.total_amount) for e in expected) > 2 * cent:
            add("TOTAL_MISMATCH", "error", "total_amount", "Subtotal − discount + tax + shipping does not equal the total.",
                expected[0], invoice.total_amount)  # fmt: skip
    return issues


def still_applies(issue: Issue, original: Invoice, current: Invoice) -> bool:
    """Extraction-time issues are settled once a person changes the field."""
    if issue.field is None:
        return True
    return field_value(original, issue.field) == field_value(current, issue.field)


ORDER = {"error": 0, "warning": 1, "info": 2}


def all_issues(
    current: Invoice,
    original: Invoice,
    extraction_issues: Iterable[Issue],
    sha256: str = "",
    earlier: Iterable[Known] = (),
    today: dt.date | None = None,
) -> list[Issue]:
    issues = duplicates(current, sha256, earlier) + validate(current, today)
    issues += [i for i in extraction_issues if still_applies(i, original, current)]
    # "Missing" adds nothing where the printed value could not be read.
    unreadable = {i.field for i in issues if i.code.startswith(("UNREADABLE", "UNKNOWN"))}
    issues = [i for i in issues if not (i.code in ("MISSING_REQUIRED", "MISSING_OPTIONAL", "LINE_INCOMPLETE") and i.field in unreadable)]
    return sorted(issues, key=lambda i: ORDER[i.severity])

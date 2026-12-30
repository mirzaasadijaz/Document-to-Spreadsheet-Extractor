"""Data models.

``RawInvoice`` is what an extraction engine returns: every value exactly as it
is printed on the document. ``Invoice`` is the typed record that the
deterministic code derives from it and that people review and export.
"""

from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field

MAX_LINE_ITEMS = 500


class RawLineItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str | None = Field(description="Item text as printed")
    quantity: str | None = Field(description="Quantity as printed, with its unit if any")
    unit_price: str | None = Field(description="Unit price as printed")
    line_total: str | None = Field(description="Line amount as printed")


class RawTax(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str = Field(description="Tax label as printed, for example 'VAT 20%' or 'CGST'")
    rate: str | None = Field(description="Rate as printed, for example '20%'")
    amount: str = Field(description="Tax amount as printed")


class RawInvoice(BaseModel):
    """All fields are required keys; a value that is not printed is null."""

    model_config = ConfigDict(extra="forbid")

    invoice_number: str | None = Field(description="Invoice number or ID")
    supplier_name: str | None = Field(description="Company that issued the invoice")
    supplier_address: str | None = Field(description="Supplier postal address, lines joined with ', '")
    customer_name: str | None = Field(description="Company or person billed; name only")
    invoice_date: str | None = Field(description="Issue date as printed")
    due_date: str | None = Field(description="Payment due date as printed; null if only terms are given")
    currency: str | None = Field(description="Currency code if printed, otherwise the printed symbol")
    subtotal: str | None = Field(description="Sum before discount, tax and shipping, as printed")
    discount: str | None = Field(description="Invoice-level discount amount as printed")
    taxes: list[RawTax] = Field(description="One entry per printed tax summary line; empty if none")
    shipping: str | None = Field(description="Shipping, freight or delivery charge as printed")
    total_amount: str | None = Field(description="Final amount payable as printed")
    tax_inclusive: bool = Field(description="True only if the document says prices already include tax")
    line_items: list[RawLineItem] = Field(description="Every billed line, in document order")


# ---------------------------------------------------------------- typed record
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_LIMIT = Decimal("1e12")


def _clean_text(value):
    if isinstance(value, str):
        value = _CONTROL.sub("", value).strip()
        return value or None
    return value


def _blank_to_none(value):
    if isinstance(value, str) and not value.strip():
        return None
    if isinstance(value, float):
        return Decimal(str(value))
    return value


def _bounded(value: Decimal | None) -> Decimal | None:
    if value is None:
        return None
    if abs(value) >= _LIMIT:
        raise ValueError("number is too large")
    if value.as_tuple().exponent < -6:
        raise ValueError("use at most 6 decimal places")
    return value


def _currency(value: str | None) -> str | None:
    from .normalize import CURRENCIES

    if value is None:
        return None
    value = value.upper()
    if value not in CURRENCIES:
        raise ValueError("use a three-letter currency code such as USD")
    return value


Text = Annotated[Annotated[str, Field(max_length=500)] | None, BeforeValidator(_clean_text)]
Number = Annotated[
    Annotated[Decimal, Field(allow_inf_nan=False)] | None,
    BeforeValidator(_blank_to_none),
    AfterValidator(_bounded),
]
Day = Annotated[dt.date | None, BeforeValidator(_blank_to_none)]
Currency = Annotated[str | None, BeforeValidator(_clean_text), AfterValidator(_currency)]


class LineItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: Text = None
    quantity: Number = None
    unit_price: Number = None
    line_total: Number = None


class Invoice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    invoice_number: Text = None
    supplier_name: Text = None
    supplier_address: Text = None
    customer_name: Text = None
    invoice_date: Day = None
    due_date: Day = None
    currency: Currency = None
    subtotal: Number = None
    discount: Number = None
    tax_rate: Number = None
    tax: Number = None
    shipping: Number = None
    total_amount: Number = None
    tax_inclusive: bool = False
    line_items: list[LineItem] = Field(default_factory=list, max_length=MAX_LINE_ITEMS)


HEADER_FIELDS = tuple(name for name in Invoice.model_fields if name != "line_items")
LINE_FIELDS = tuple(LineItem.model_fields)

Severity = Literal["error", "warning", "info"]


class Issue(BaseModel):
    code: str
    severity: Severity
    message: str
    field: str | None = None  # "total_amount" or "line_items.2.quantity"
    expected: str | None = None
    found: str | None = None
    related_id: str | None = None


# ---------------------------------------------------------------- parsed PDF
class Word(BaseModel):
    page: int
    x0: float
    y0: float
    x1: float
    y1: float
    text: str


class ParsedPage(BaseModel):
    number: int
    width: float
    height: float
    chars: int
    has_images: bool


class ParsedDocument(BaseModel):
    pages: list[ParsedPage]
    words: list[Word]
    metadata: dict[str, str] = Field(default_factory=dict)


def field_value(invoice: Invoice, path: str):
    """Read ``total_amount`` or ``line_items.0.quantity`` from an invoice."""
    parts = path.split(".")
    if len(parts) == 1:
        return getattr(invoice, path, None)
    index = int(parts[1])
    if index >= len(invoice.line_items):
        return None
    return getattr(invoice.line_items[index], parts[2], None)

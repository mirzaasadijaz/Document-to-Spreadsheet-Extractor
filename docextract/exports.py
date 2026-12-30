"""Excel and CSV exports."""

from __future__ import annotations

import io
import re
from decimal import Decimal

import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .models import Issue
from .normalize import NO_DECIMALS
from .service import changed_fields
from .storage import Record

SUMMARY = [
    "Invoice number", "Supplier", "Supplier address", "Customer", "Invoice date", "Due date", "Currency",
    "Subtotal", "Discount", "Tax rate %", "Tax", "Shipping", "Total", "Tax included in prices", "Line items",
    "Status", "Errors", "Warnings", "Corrected by reviewer", "Extracted by", "Source file",
]  # fmt: skip
LINES = [
    "Invoice number", "Supplier", "Line", "Description", "Quantity", "Unit price", "Line total", "Currency", "Source file",
]  # fmt: skip
REPORT = ["Invoice number", "Supplier", "Severity", "Check", "Field", "Message", "Expected", "Found", "Status", "Source file"]

MONEY = {"Subtotal", "Discount", "Tax", "Shipping", "Total", "Unit price", "Line total"}
DATES = {"Invoice date", "Due date"}
NUMERIC = MONEY | {"Quantity", "Tax rate %", "Line", "Line items", "Errors", "Warnings"}
WRAP = {"Corrected by reviewer", "Supplier address", "Description", "Message"}
WIDTHS = {"Supplier address": 38, "Description": 44, "Message": 60, "Corrected by reviewer": 34, "Extracted by": 32}

SHEETS = {"summary": "Invoice summaries", "line_items": "Invoice line items", "validation": "Validation report"}
Reviewed = list[tuple[Record, list[Issue]]]

_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r", "\n", "＝", "＋", "－", "＠", "|")


def _status(status: str) -> str:
    return status.replace("_", " ").capitalize()


def _field_label(path: str | None) -> str:
    if not path:
        return "Document"
    parts = path.split(".")
    if parts[0] == "line_items" and len(parts) == 3:
        return f"Line {int(parts[1]) + 1}: {parts[2].replace('_', ' ')}"
    if parts[0] == "line_items" and len(parts) == 2:
        return f"Line {int(parts[1]) + 1}"
    return parts[0].replace("_", " ").capitalize()


def _corrections(record: Record) -> str | None:
    """What a person changed, so corrected values can be told from printed ones."""
    changed = changed_fields(record.extracted, record.invoice) if record.extracted else []
    return ", ".join(_field_label(path) for path in changed) or None


def build_frames(reviewed: Reviewed) -> dict[str, pd.DataFrame]:
    summary, lines, report = [], [], []
    for record, issues in reviewed:
        invoice = record.invoice
        counts = {s: sum(i.severity == s for i in issues) for s in ("error", "warning")}
        summary.append([
            invoice.invoice_number, invoice.supplier_name, invoice.supplier_address, invoice.customer_name,
            invoice.invoice_date, invoice.due_date, invoice.currency, invoice.subtotal, invoice.discount,
            invoice.tax_rate, invoice.tax, invoice.shipping, invoice.total_amount,
            "Yes" if invoice.tax_inclusive else "No", len(invoice.line_items), _status(record.status),
            counts["error"], counts["warning"], _corrections(record), record.engine, record.filename,
        ])  # fmt: skip
        for n, item in enumerate(invoice.line_items, 1):
            lines.append([
                invoice.invoice_number, invoice.supplier_name, n, item.description, item.quantity,
                item.unit_price, item.line_total, invoice.currency, record.filename,
            ])  # fmt: skip
        for issue in issues:
            report.append([
                invoice.invoice_number, invoice.supplier_name, issue.severity.capitalize(),
                issue.code.replace("_", " ").capitalize(), _field_label(issue.field), issue.message,
                issue.expected, issue.found, _status(record.status), record.filename,
            ])  # fmt: skip
        if not issues:
            report.append([
                invoice.invoice_number, invoice.supplier_name, "Passed", "All checks", "Document",
                "No issues found.", None, None, _status(record.status), record.filename,
            ])  # fmt: skip
    return {
        "summary": pd.DataFrame(summary, columns=SUMMARY, dtype=object),
        "line_items": pd.DataFrame(lines, columns=LINES, dtype=object),
        "validation": pd.DataFrame(report, columns=REPORT, dtype=object),
    }


# ---------------------------------------------------------------- CSV
def csv_safe(value):
    """Neutralise text that a spreadsheet would run as a formula.

    CSV has no cell types, so a leading apostrophe marks the value as text.
    Real numbers are left alone: a negative amount is not a formula.
    """
    if not isinstance(value, str):
        return value
    value = _ILLEGAL.sub("", value)
    return f"'{value}" if value.lstrip(" \u00a0").startswith(_FORMULA_START) else value


def to_csv(reviewed: Reviewed, sheet: str) -> bytes:
    frame = build_frames(reviewed)[sheet]
    frame = frame.map(lambda v: f"{v:f}" if isinstance(v, Decimal) else csv_safe(v))
    # The byte order mark makes Excel read the file as UTF-8.
    return frame.to_csv(index=False, lineterminator="\r\n").encode("utf-8-sig")


# ---------------------------------------------------------------- Excel
_HEADER_FILL = PatternFill("solid", fgColor="12372F")
_BAND_FILL = PatternFill("solid", fgColor="F3F7F5")
_RULE = Border(bottom=Side(style="thin", color="DCE4E0"))
_SEVERITY = {
    "Error": ("FBE4E1", "9B1C10"),
    "Warning": ("FDF0D5", "7A4B00"),
    "Info": ("E6EEF6", "24476B"),
    "Passed": ("E0F2E9", "14573C"),
}


def _write_cell(cell, value) -> None:
    if value is None:
        return
    if isinstance(value, str):
        cell.value = _ILLEGAL.sub("", value)
        # Store as text whatever it starts with, so "=..." can never be a formula,
        # and keep it text if someone later edits the cell in Excel.
        cell.data_type = "s"
        if cell.value.lstrip().startswith(_FORMULA_START):
            cell.quotePrefix = True
    else:
        cell.value = value


def _write_sheet(workbook: Workbook, title: str, frame: pd.DataFrame, places: dict) -> None:
    sheet = workbook.create_sheet(title)
    names = list(frame.columns)
    for column, name in enumerate(names, 1):
        cell = sheet.cell(1, column, name)
        cell.font = Font(name="Calibri", bold=True, color="FFFFFF")
        cell.fill = _HEADER_FILL
        cell.alignment = Alignment(
            horizontal="right" if name in NUMERIC else "left", vertical="center", wrap_text=True, indent=int(name not in NUMERIC)
        )
    sheet.row_dimensions[1].height = 30

    for r, row in enumerate(frame.itertuples(index=False), 2):
        currency = row[names.index("Currency")] if "Currency" in names else None
        for c, (name, value) in enumerate(zip(names, row, strict=True), 1):
            cell = sheet.cell(r, c)
            _write_cell(cell, value)
            cell.border = _RULE
            if name in NUMERIC:
                cell.alignment = Alignment(vertical="top", horizontal="right")
            else:  # the indent keeps text clear of a right-aligned number beside it
                cell.alignment = Alignment(vertical="top", horizontal="left", indent=1, wrap_text=name in WRAP)
            if r % 2:
                cell.fill = _BAND_FILL
            if name in MONEY:
                cell.number_format = "#,##0" if places.get(currency) == 0 else "#,##0.00"
            elif name in DATES:
                cell.number_format = "yyyy-mm-dd"
            elif name in ("Quantity", "Tax rate %"):
                cell.number_format = "#,##0.######" if value is not None and value % 1 else "#,##0"
            elif name == "Severity" and value in _SEVERITY:
                fill, ink = _SEVERITY[value]
                cell.fill = PatternFill("solid", fgColor=fill)
                cell.font = Font(name="Calibri", bold=True, color=ink)
            elif name in ("Errors", "Warnings") and value:
                cell.font = Font(name="Calibri", bold=True, color=_SEVERITY[name[:-1]][1])

    for c, name in enumerate(names, 1):
        longest = max([len(str(v)) for v in frame[name] if v is not None] + [len(name)])
        sheet.column_dimensions[get_column_letter(c)].width = WIDTHS.get(name) or min(max(longest + 3, 11), 36)
    sheet.freeze_panes = "B2"
    sheet.auto_filter.ref = f"A1:{get_column_letter(len(names))}{max(len(frame) + 1, 1)}"
    sheet.sheet_view.showGridLines = False
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.fitToWidth, sheet.page_setup.fitToHeight = 1, 0
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.print_title_rows = "1:1"


def to_xlsx(reviewed: Reviewed) -> bytes:
    workbook = Workbook()
    workbook.remove(workbook.active)
    workbook.properties.creator = "DocExtract"
    workbook.properties.title = "DocExtract invoice export"
    places = dict.fromkeys(NO_DECIMALS, 0)
    frames = build_frames(reviewed)
    for key, title in SHEETS.items():
        _write_sheet(workbook, title, frames[key], places)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()

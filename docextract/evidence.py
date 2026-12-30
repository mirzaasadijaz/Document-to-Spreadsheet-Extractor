"""Checks extracted values against the document and finds where they are printed.

A value that cannot be found in the PDF text was changed or made up by the
engine, so it is flagged. Values that are found get a box that the review
screen highlights.
"""

from __future__ import annotations

import re
import unicodedata

from .layout import build_rows
from .models import Issue, ParsedDocument, RawInvoice, Word

Box = dict  # {"page": int, "x0": 0..1, "y0": 0..1, "x1": 0..1, "y1": 0..1}

_HINTS = {
    "subtotal": r"sub|zwischen|net|taxable|total ht",
    "discount": r"discount|rabatt|remise",
    "tax": r"tax|vat|gst|pst|mwst|tva",
    "shipping": r"ship|freight|deliver|versand|port",
    "total_amount": r"grand|due|payable|gesamt|ttc|^(?!.*sub).*total",
    "due_date": r"due|pay|fällig|échéance",
}


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).casefold()


class Locator:
    def __init__(self, parsed: ParsedDocument):
        self._sizes = {p.number: (p.width, p.height) for p in parsed.pages}
        # Search both the PDF's own order and visual rows: a phrase may be
        # contiguous in only one of them.
        self._orders: list[list[Word]] = [parsed.words, [w for row in build_rows(parsed) for w in row.words]]
        self._row_text: dict[tuple, str] = {}
        for row in build_rows(parsed):
            for word in row.words:
                self._row_text[self._key(word)] = row.text.casefold()

    @staticmethod
    def _key(word: Word) -> tuple:
        return (word.page, word.x0, word.y0, word.text)

    def _matches(self, value: str) -> list[list[Word]]:
        target = _squash(value).strip(".,:;")
        if not target:
            return []
        found: list[list[Word]] = []
        for words in self._orders:
            for start, first in enumerate(words):
                joined, end = "", start
                while end < len(words) and len(joined) < len(target) + 3 and words[end].page == first.page:
                    joined += _squash(words[end].text)
                    end += 1
                    if self._equals(joined, target):
                        found.append(words[start:end])
                        break
            if found:
                break
        return found

    @staticmethod
    def _equals(joined: str, target: str) -> bool:
        if joined == target or joined.strip(".,:;()") == target.strip("()"):
            return True
        # Allow currency signs and similar around a number, never extra digits.
        at = joined.find(target)
        if at < 0 or len(joined) - len(target) > 4:
            return False
        around = joined[:at] + joined[at + len(target) :]
        return target[-1:].isdigit() and not re.search(r"[\d.,\-]", around)

    def _box(self, words: list[Word]) -> Box:
        width, height = self._sizes[words[0].page]
        return {
            "page": words[0].page,
            "x0": round(min(w.x0 for w in words) / width, 4),
            "y0": round(min(w.y0 for w in words) / height, 4),
            "x1": round(max(w.x1 for w in words) / width, 4),
            "y1": round(max(w.y1 for w in words) / height, 4),
        }

    def locate(self, value: str, field: str = "", near: Box | None = None) -> Box | None:
        matches = self._matches(value)
        if not matches:
            return None
        if near:
            same_page = [m for m in matches if m[0].page == near["page"]] or matches
            return min((self._box(m) for m in same_page), key=lambda b: abs(b["y0"] - near["y0"]))
        hint = _HINTS.get(field)
        if hint:
            hinted = [m for m in matches if re.search(hint, self._row_text.get(self._key(m[0]), ""))]
            return self._box((hinted or matches)[-1])
        return self._box(matches[0])

    def locate_parts(self, value: str) -> Box | None:
        """For text that spans lines: every comma-separated part must be printed."""
        whole = self.locate(value)
        if whole:
            return whole
        parts = [p for p in re.split(r"[,\n]", value) if p.strip()]
        boxes = []
        for part in parts:
            box = self.locate(part)
            if box is None:
                return None
            boxes.append(box)
        page = boxes[0]["page"]
        boxes = [b for b in boxes if b["page"] == page]
        return {
            "page": page,
            "x0": min(b["x0"] for b in boxes), "y0": min(b["y0"] for b in boxes),
            "x1": max(b["x1"] for b in boxes), "y1": max(b["y1"] for b in boxes),
        }  # fmt: skip


def collect(raw: RawInvoice, parsed: ParsedDocument) -> tuple[dict[str, Box], list[Issue]]:
    """Return a box per field path, plus an issue for each value not in the document."""
    locator = Locator(parsed)
    boxes: dict[str, Box] = {}
    issues: list[Issue] = []

    def record(path: str, value: str | None, box: Box | None) -> None:
        if not value or not value.strip():
            return
        if box:
            boxes.setdefault(path, box)
        else:
            issues.append(
                Issue(
                    code="NOT_IN_DOCUMENT",
                    severity="warning",
                    field=path,
                    message=f"“{value[:80]}” was extracted but is not printed in the document text.",
                    found=value[:200],
                )
            )

    for name in ("invoice_number", "invoice_date", "due_date", "subtotal", "discount", "shipping", "total_amount", "currency"):
        value = getattr(raw, name)
        if value:
            box = locator.locate(value, name)
            if box is None and name == "currency" and any(value in w.text for w in parsed.words):
                box = boxes.get("total_amount")  # a symbol attached to an amount
                if box is None:
                    continue
            record(name, value, box)
    for name in ("supplier_name", "supplier_address", "customer_name"):
        value = getattr(raw, name)
        if value:
            record(name, value, locator.locate_parts(value))
    for tax in raw.taxes:
        record("tax", tax.amount, locator.locate(tax.amount, "tax"))

    row: Box | None = None
    for n, item in enumerate(raw.line_items):
        anchor = None
        if item.description:
            anchor = locator.locate(item.description) or locator.locate_parts(item.description)
            record(f"line_items.{n}.description", item.description, anchor)
        row = anchor or row
        for name in ("quantity", "unit_price", "line_total"):
            value = getattr(item, name)
            if value:
                record(f"line_items.{n}.{name}", value, locator.locate(value, near=row))
    return boxes, issues


# ---------------------------------------------------------------- whole-document checks
_INJECTION = re.compile(
    r"(?:ignore|disregard|forget|override)\s+(?:\w+\s+){0,3}(?:instructions?|prompts?|rules)"
    r"|you are (?:now )?an? (?:ai|assistant|language model)"
    r"|(?:system|assistant)\s*(?:prompt)?\s*:\s*\w+"
    r"|mark (?:this )?(?:invoice |document )?as approved",
    re.I,
)
_INVOICE_WORDS = re.compile(r"invoice|rechnung|facture|factura|fattura|bill to|amount due|total due", re.I)


def document_issues(parsed: ParsedDocument) -> list[Issue]:
    issues = []
    text = " ".join(w.text for w in parsed.words)
    if _INJECTION.search(text):
        issues.append(
            Issue(
                code="SUSPICIOUS_TEXT",
                severity="warning",
                message="The document contains text that looks like instructions to an AI system. "
                "It was treated as plain data. Check the values carefully.",
            )
        )
    if not _INVOICE_WORDS.search(text):
        issues.append(
            Issue(
                code="NOT_AN_INVOICE",
                severity="warning",
                message="This document does not mention an invoice. Only invoices are supported.",
            )
        )
    empty = [p.number + 1 for p in parsed.pages if p.chars < 5 and p.has_images]
    if empty:
        issues.append(
            Issue(
                code="SCANNED_PAGE",
                severity="warning",
                message=f"Page {', '.join(map(str, empty))} is a scan and was not read.",
            )
        )
    return issues

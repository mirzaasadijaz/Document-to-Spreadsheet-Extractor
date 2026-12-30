"""The demo engine: label matching and table geometry, with no AI.

It really reads each PDF, so demo results are genuine output of this code and
not stored answers. It knows common English, German and French labels and will
miss fields on layouts it was not designed for. That is what the review step,
and live mode, are for.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from ..layout import Row, Segment, build_rows
from ..models import ParsedDocument, RawInvoice, RawLineItem, RawTax
from ..normalize import CURRENCIES, SYMBOLS, parse_date, parse_number, parse_quantity

_NO = r"(?:number|num|no|nr|id|#|n°|nº)\.?"

# Lists run from most to least specific. The first pattern that finds a value wins.
LABELS: dict[str, list[str]] = {
    "invoice_number": [
        rf"(?:tax |vat )?invoice\s*{_NO}",
        r"rechnungs(?:nummer|nr)\.?",
        rf"facture\s*{_NO}",
        rf"(?:bill|reference)\s*{_NO}",
        r"invoice|rechnung|facture",
    ],
    "invoice_date": [
        r"invoice date|date of invoice|rechnungsdatum|date de facture",
        r"date of issue|issue date|date issued|issued(?: on)?|dated",
        r"date|datum",
    ],
    "due_date": [
        r"(?:payment )?due(?: date| on| by)?|date due|pay(?:ment)? by|fällig(?: am)?|fälligkeitsdatum"
        r"|zahlbar bis|échéance|date d'échéance",
    ],
    "customer_name": [
        r"(?:ship to ?/ ?)?bill(?:ed)? to(?: ?/ ?ship to)?|invoice(?:d)? to|sold to|customer(?: name)?|client"
        r"|buyer|rechnungsempfänger|kunde|facturé à",
    ],
    "supplier_name": [r"from|supplier|seller|vendor|issued by|lieferant|verkäufer|fournisseur"],
    "currency": [r"currency|währung|devise"],
    "subtotal": [
        r"sub[\s-]?total|zwischensumme|nettobetrag|total ht|sous-total",
        r"net(?: total| amount)?|taxable (?:value|amount)",
    ],
    "discount": [r"(?:[\w-]+ )?discount|rabatt|remise"],
    "shipping": [r"shipping(?: (?:and|&) handling)?|freight|delivery(?: charge)?|postage|versand(?:kosten)?|frais de port"],
    "total_amount": [
        r"grand total|total due|amount due|balance due|total amount(?: due)?|total payable|gesamtbetrag"
        r"|rechnungsbetrag|total ttc|invoice total",
        r"total",
    ],
}
_TAX = r"(?:sales tax|consumption tax|vat|gst|pst|hst|qst|cgst|sgst|igst|mwst|ust|tva|iva|tax)\b(?!\W*(?:id|no|nr|num|reg))"
_CODE = r"(?:\s*\(?(?:" + "|".join(sorted(CURRENCIES)) + r")\)?)?"
_EXTRA = r"(?:\s*[(@]?\s*\d+(?:[.,]\d+)?\s*%\s*\)?)?" + _CODE  # "(10%)", "@ 20%", "GBP"

COLUMNS = {
    "description": r"description(?: of goods)?|item|details?|product|service|article|bezeichnung|beschreibung|désignation",
    "quantity": r"qty|quantity|units|hours|menge|anzahl|quantité|qté",
    "unit_price": r"(?:unit )?(?:price|cost)|rate|unit|einzelpreis|preis|prix unitaire(?: ht)?|p\.?u\.?",
    "line_total": r"(?:ext\.? |line |net )?(?:amount|total)|net|gesamt|betrag|montant|total ht",
    "ignored": r"pos\.?|s\.?no\.?|#|sku|code|hsn(?:/sac)?|vat|tax|tva|mwst\.?",
}
_TITLE = re.compile(
    r"(?:(?:tax|vat|copy|commercial|wholesale|original|proforma|sales)\s+)*(?:invoice|rechnung|facture|bill|copy)\W*", re.I
)
_NOT_ADDRESS = re.compile(r"@|www\.|https?:|\b(?:tel|phone|fax|vat|gstin|ust|abn|tax id|siret|invoice|rechnung|facture)\b", re.I)
_INCLUSIVE = re.compile(r"\b(?:includ\w+|incl\.?|inkl\w*\.?)\s+(?:of\s+)?" + _TAX + r"|" + _TAX + r"[^\n]*\((?:included|incl\.?)\)", re.I)


def _is_amount(text: str) -> bool:
    return "%" not in text and parse_number(text)[0] is not None


def _is_date(text: str) -> bool:
    return parse_date(text)[0] is not None


def _compile(pattern: str) -> re.Pattern:
    return re.compile(rf"(?:{pattern})(?P<extra>{_EXTRA})\s*[:.]?(?:\s+(?P<rest>\S.*))?", re.I)


_COMPILED = {name: [_compile(p) for p in patterns] for name, patterns in LABELS.items()}
_BARE_LABELS = [
    re.compile(rf"(?:{p}){_EXTRA}\s*[:.]?", re.I) for patterns in LABELS.values() for p in patterns
]
_TAX_LABEL = re.compile(rf"(?P<label>{_TAX}\.?[^\d]*(?:(?P<rate>\d+(?:[.,]\d+)?\s*%)[^\d]*)?)(?P<rest>\S*\d.*)?", re.I)


def _is_label(text: str) -> bool:
    return any(p.fullmatch(text.strip()) for p in _BARE_LABELS)


@dataclass
class _Hit:
    value: str
    row: int
    segment: Segment  # the segment that holds the value
    label: str


class _Reader:
    def __init__(self, parsed: ParsedDocument):
        self.rows = build_rows(parsed)
        self.header_rows: set[int] = set()
        self.item_rows: set[int] = set()

    # ------------------------------------------------------------ label lookup
    def right_of(self, r: int, s: int) -> Segment | None:
        segments = self.rows[r].segments
        return segments[s + 1] if s + 1 < len(segments) else None

    def below(self, r: int, segment: Segment, reach: float = 2.4) -> tuple[int, Segment] | None:
        """The nearest segment underneath that lines up with ``segment``."""
        for n in range(r + 1, min(r + 8, len(self.rows))):
            other = self.rows[n]
            if other.page != self.rows[r].page:
                return None
            height = segment.height
            for candidate in other.segments:
                if not 0 < candidate.y0 - segment.y0 <= reach * height:
                    continue
                centred = abs((candidate.x0 + candidate.x1) - (segment.x0 + segment.x1)) / 2 < height * 0.3
                if abs(candidate.x0 - segment.x0) < height * 0.4 or abs(candidate.x1 - segment.x1) < height * 0.4 or centred:
                    return n, candidate
        return None

    def find(self, field: str, accept: Callable[[str], bool], last: bool = False) -> _Hit | None:
        for pattern in _COMPILED[field]:
            hits = []
            for r, row in enumerate(self.rows):
                if r in self.header_rows or r in self.item_rows:
                    continue
                for s, segment in enumerate(row.segments):
                    match = pattern.fullmatch(segment.text)
                    if match:
                        hit = self._value(r, s, segment, match["rest"], accept)
                        if hit:
                            hits.append(hit)
            if hits:
                return hits[-1] if last else hits[0]
        return None

    def _value(self, r, s, segment, rest, accept) -> _Hit | None:
        if rest:
            return _Hit(rest, r, segment, segment.text) if accept(rest) else None
        right = self.right_of(r, s)
        if right and not _is_label(right.text) and accept(right.text):
            return _Hit(right.text, r, right, segment.text)
        under = self.below(r, segment)
        if under and not _is_label(under[1].text) and accept(under[1].text):
            return _Hit(under[1].text, under[0], under[1], segment.text)
        return None

    # ------------------------------------------------------------ line items
    def classify_header(self, row: Row) -> list[tuple[str, Segment]] | None:
        columns = []
        for segment in row.segments:
            text = re.sub(_CODE + r"\s*$", "", segment.text.strip()).strip() or segment.text
            for name, pattern in COLUMNS.items():
                if re.fullmatch(pattern, text, re.I):
                    columns.append((name, segment))
                    break
        names = {name for name, _ in columns}
        if "description" in names and len(names & {"quantity", "unit_price", "line_total"}) >= 2:
            return columns
        return None

    def line_items(self) -> list[RawLineItem]:
        items: list[dict[str, str]] = []
        columns = None
        previous: Row | None = None
        for r, row in enumerate(self.rows):
            header = self.classify_header(row)
            if header:
                columns, previous = header, None
                self.header_rows.add(r)
                continue
            if columns is None:
                continue
            cells = self._cells(row, columns)
            if self._ends_table(row, cells):
                columns = None
                continue
            has_amount = "line_total" in cells or ("quantity" in cells and "unit_price" in cells)
            if has_amount:
                items.append(cells)
                self.item_rows.add(r)
                previous = row
            elif set(cells) == {"description"} and previous and row.page == previous.page:
                if row.y0 - previous.y1 < (row.y1 - row.y0) * 0.6:  # a wrapped description
                    items[-1]["description"] = f"{items[-1].get('description', '')} {cells['description']}".strip()
                    self.item_rows.add(r)
                    previous = row
        return [
            RawLineItem(**{k: c.get(k) for k in ("description", "quantity", "unit_price", "line_total")}) for c in items
        ]

    @staticmethod
    def _cells(row: Row, columns) -> dict[str, str]:
        cells: dict[str, str] = {}
        for segment in row.segments:

            def distance(column, segment=segment):
                head = column[1]
                return min(
                    abs(segment.x0 - head.x0),
                    abs(segment.x1 - head.x1),
                    abs((segment.x0 + segment.x1) - (head.x0 + head.x1)) / 2,
                )

            name = min(columns, key=distance)[0]
            if name == "quantity" and parse_quantity(segment.text)[0] is None:
                name = "description"
            elif name in ("unit_price", "line_total") and not _is_amount(segment.text):
                name = "description"
            if name != "ignored":
                if name == "description" and name in cells:
                    cells[name] += f" {segment.text}"
                else:
                    cells.setdefault(name, segment.text)
        return cells

    @staticmethod
    def _ends_table(row: Row, cells: dict[str, str]) -> bool:
        if "quantity" in cells and "unit_price" in cells:
            return False
        for segment in row.segments:
            if _TAX_LABEL.fullmatch(segment.text):
                return True
            for field in ("subtotal", "discount", "shipping", "total_amount"):
                if any(p.fullmatch(segment.text) for p in _COMPILED[field]):
                    return True
        return False

    # ------------------------------------------------------------ parties
    def supplier(self) -> tuple[str | None, str | None]:
        hit = self.find("supplier_name", lambda t: not _is_date(t) and not _is_amount(t))
        if hit:
            row, segment, name = hit.row, hit.segment, hit.value
        else:
            best = None
            for r, row_ in enumerate(self.rows):
                page_height = max(x.y1 for x in self.rows if x.page == row_.page)
                if row_.page != 0 or r in self.header_rows or row_.y0 > page_height * 0.35:
                    break
                for segment_ in row_.segments:
                    text = segment_.text
                    if _TITLE.fullmatch(text) or _is_label(text) or _is_amount(text) or not re.search(r"[^\W\d_]{2}", text):
                        continue
                    if best is None or segment_.height > best[1].height * 1.05:
                        best = (r, segment_)
            if best is None:
                return None, None
            row, segment = best
            name = segment.text
        lines, current, at = [], segment, row
        while len(lines) < 4:
            under = self.below(at, current, reach=3.0)
            if under is None:
                break
            at, current = under
            if _NOT_ADDRESS.search(current.text) or _is_label(current.text) or _is_date(current.text):
                break
            lines.append(current.text)
        address = ", ".join(lines)
        return name, address if re.search(r"\d", address) else None

    # ------------------------------------------------------------ money
    def taxes(self) -> list[RawTax]:
        found = []
        for r, row in enumerate(self.rows):
            if r in self.header_rows or r in self.item_rows:
                continue
            for s, segment in enumerate(row.segments):
                match = _TAX_LABEL.fullmatch(segment.text)
                if not match or _TITLE.fullmatch(segment.text):
                    continue
                hit = self._value(r, s, segment, match["rest"], _is_amount)
                if hit:
                    found.append(RawTax(label=match["label"].strip(), rate=match["rate"], amount=hit.value))
        return found

    def currency(self, total: _Hit | None) -> str | None:
        hit = self.find("currency", lambda t: t.strip().upper() in CURRENCIES)
        if hit:
            return hit.value.strip()
        places = [total.label, total.value] if total else []
        places += [s.text for r in sorted(self.header_rows) for s in self.rows[r].segments]
        for text in places:
            for token in re.findall(r"\b[A-Z]{3}\b", text):
                if token in CURRENCIES:
                    return token
        if total:
            for symbol in SYMBOLS:
                if symbol in total.value:
                    return symbol
        return None


class RuleEngine:
    name = "Demo: rule-based parser (no AI)"
    simulated = True

    def extract(self, parsed: ParsedDocument) -> RawInvoice:
        reader = _Reader(parsed)
        items = reader.line_items()  # first: it marks which rows belong to the table

        def value(hit: _Hit | None) -> str | None:
            return hit.value if hit else None

        number = reader.find("invoice_number", lambda t: bool(re.fullmatch(r"[\w][\w/.\-]*", t) and re.search(r"\d", t)))
        total = reader.find("total_amount", _is_amount, last=True)
        supplier, address = reader.supplier()
        return RawInvoice(
            invoice_number=value(number),
            supplier_name=supplier,
            supplier_address=address,
            customer_name=value(reader.find("customer_name", lambda t: not _is_date(t) and not _is_amount(t))),
            invoice_date=value(reader.find("invoice_date", _is_date)),
            due_date=value(reader.find("due_date", _is_date)),
            currency=reader.currency(total),
            subtotal=value(reader.find("subtotal", _is_amount, last=True)),
            discount=value(reader.find("discount", _is_amount, last=True)),
            taxes=reader.taxes(),
            shipping=value(reader.find("shipping", _is_amount, last=True)),
            total_amount=value(total),
            tax_inclusive=any(_INCLUSIVE.search(row.text) for row in reader.rows),
            line_items=items,
        )

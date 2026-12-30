"""Deterministic conversion of printed values into dates, numbers and codes.

Nothing here guesses silently: when a printed value can be read in more than
one way, the chosen reading comes with an issue for the reviewer.
"""

from __future__ import annotations

import datetime as dt
import re
import unicodedata
from decimal import Decimal, InvalidOperation

from .models import Invoice, Issue, LineItem, RawInvoice

CURRENCIES = frozenset(
    """AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BRL BSD BTN BWP BYN
    BZD CAD CDF CHF CLP CNY COP CRC CUP CVE CZK DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP
    GMD GNF GTQ GYD HKD HNL HTG HUF IDR ILS INR IQD IRR ISK JMD JOD JPY KES KGS KHR KMF KPW KRW KWD KYD
    KZT LAK LBP LKR LRD LSL LYD MAD MDL MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN MYR MZN NAD NGN NIO NOK
    NPR NZD OMR PAB PEN PGK PHP PKR PLN PYG QAR RON RSD RUB RWF SAR SBD SCR SDG SEK SGD SHP SLE SOS SRD
    SSP STN SVC SYP SZL THB TJS TMT TND TOP TRY TTD TWD TZS UAH UGX USD UYU UZS VES VND VUV WST XAF XCD
    XOF XPF YER ZAR ZMW ZWG""".split()
)
NO_DECIMALS = frozenset({"JPY", "KRW", "VND", "CLP", "ISK", "UGX", "XAF", "XOF", "XPF", "PYG", "RWF"})

# Longest first, so that "US$" is tried before "$".
SYMBOLS = {
    "US$": ("USD", False), "CA$": ("CAD", False), "AU$": ("AUD", False), "NZ$": ("NZD", False),
    "HK$": ("HKD", False), "C$": ("CAD", False), "A$": ("AUD", False), "S$": ("SGD", False),
    "R$": ("BRL", False), "Rs.": ("INR", True), "Rs": ("INR", True), "Kč": ("CZK", False),
    "zł": ("PLN", False), "Fr.": ("CHF", False), "€": ("EUR", False), "£": ("GBP", True),
    "₹": ("INR", False), "₺": ("TRY", False), "₩": ("KRW", False), "₪": ("ILS", False),
    "₫": ("VND", False), "฿": ("THB", False), "$": ("USD", True), "¥": ("JPY", True),
}  # fmt: skip
# The pound sign is shared too, but GBP is by far its main use, so no warning.
_QUIET = {"£"}

_MONTHS = {
    "jan": 1, "januar": 1, "january": 1, "janvier": 1, "enero": 1, "janv": 1,
    "feb": 2, "februar": 2, "february": 2, "fevrier": 2, "febrero": 2, "fevr": 2,
    "mar": 3, "march": 3, "marz": 3, "mars": 3, "marzo": 3,
    "apr": 4, "april": 4, "avril": 4, "abril": 4, "avr": 4,
    "may": 5, "mai": 5, "mayo": 5,
    "jun": 6, "june": 6, "juni": 6, "juin": 6, "junio": 6,
    "jul": 7, "july": 7, "juli": 7, "juillet": 7, "julio": 7, "juil": 7,
    "aug": 8, "august": 8, "aout": 8, "agosto": 8,
    "sep": 9, "sept": 9, "september": 9, "septembre": 9, "septiembre": 9,
    "oct": 10, "october": 10, "okt": 10, "oktober": 10, "octobre": 10, "octubre": 10,
    "nov": 11, "november": 11, "novembre": 11, "noviembre": 11,
    "dec": 12, "december": 12, "dez": 12, "dezember": 12, "decembre": 12, "diciembre": 12,
}  # fmt: skip


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    return "".join(c for c in text if not unicodedata.combining(c)).lower()


# ---------------------------------------------------------------- currency
def parse_currency(raw: str | None) -> tuple[str | None, bool]:
    """Return (code, assumed). ``assumed`` marks symbols shared by several currencies."""
    if not raw:
        return None, False
    for token in re.findall(r"[A-Za-z]{3}", raw):
        if token.upper() in CURRENCIES:
            return token.upper(), False
    for symbol, (code, shared) in SYMBOLS.items():
        if symbol in raw:
            return code, shared and symbol not in _QUIET
    return None, False


# ---------------------------------------------------------------- numbers
_SPACES = re.compile(r"[\s\u00a0\u202f\u2009'’]")


def _strip_money(raw: str) -> str:
    text = unicodedata.normalize("NFKC", raw).replace("−", "-").replace("–", "-")
    for symbol in SYMBOLS:
        text = text.replace(symbol, " ")
    text = re.sub(r"\b[A-Za-z]{3}\b", lambda m: " " if m.group().upper() in CURRENCIES else m.group(), text)
    return _SPACES.sub("", text)


def decimal_mark(values: list[str | None]) -> str | None:
    """Work out whether this document writes decimals with ',' or '.'."""
    votes = {",": 0, ".": 0}
    for raw in values:
        if not raw:
            continue
        text = re.sub(r"[^\d.,]", "", _strip_money(raw))
        last = max(text.rfind(","), text.rfind("."))
        if last < 0:
            continue
        mark, other = text[last], "." if text[last] == "," else ","
        digits_after = len(text) - last - 1
        if other in text:
            votes[mark] += 2
        elif text.count(mark) > 1:
            votes[other] += 2  # repeated mark can only be grouping
        elif digits_after != 3:
            votes[mark] += 1
    if votes[","] == votes["."]:
        return None
    return max(votes, key=votes.get)


def parse_number(raw: str | None, mark: str | None = None) -> tuple[Decimal | None, bool]:
    """Return (value, ambiguous). ``None`` means the text is not a number."""
    if raw is None or not raw.strip():
        return None, False
    text = _strip_money(raw)
    negative = False
    if text.startswith("(") and text.endswith(")"):
        negative, text = True, text[1:-1]
    if text.startswith("-") or text.endswith("-"):
        negative, text = True, text.strip("-")
    text = text.removeprefix("+")
    if not re.fullmatch(r"\d[\d.,]*|[.,]\d+", text):
        return None, False
    text = text.rstrip(".,")

    ambiguous = False
    commas, dots = text.count(","), text.count(".")
    if commas and dots:
        decimal = "," if text.rfind(",") > text.rfind(".") else "."
    elif commas + dots == 0:
        decimal = "."
    else:
        used = "," if commas else "."
        after = len(text) - text.rfind(used) - 1
        if commas + dots > 1:
            decimal = "." if used == "," else ","
        elif after != 3:
            decimal = used
        elif mark:
            decimal = mark
        else:  # "1,500" is nearly always grouping; a lone "1.500" is unclear
            decimal = "."
            ambiguous = used == "."
    grouping = "," if decimal == "." else "."
    if text.count(decimal) > 1:
        return None, False
    head, _, tail = text.partition(decimal)
    if grouping in tail:
        return None, False
    if grouping in head:
        groups = head.split(grouping)
        # Western (3) and Indian (2, then 3) grouping are both fine.
        if len(groups[-1]) != 3 or any(len(g) not in (2, 3) for g in groups[1:-1]) or not 1 <= len(groups[0]) <= 3:
            return None, False
        head = "".join(groups)
    try:
        value = Decimal(f"{head or '0'}.{tail or '0'}")
    except InvalidOperation:
        return None, False
    if not tail:
        value = Decimal(head)
    return (-value if negative else value), ambiguous


def parse_quantity(raw: str | None, mark: str | None = None) -> tuple[Decimal | None, bool]:
    """Like parse_number, but allows a trailing unit such as '12 hrs'."""
    if raw is None:
        return None, False
    return parse_number(re.sub(r"(?<=\d)\s*[^\W\d_]+\.?\s*$", "", raw.strip()), mark)


def parse_rate(raw: str | None) -> Decimal | None:
    if not raw:
        return None
    match = re.search(r"\d+(?:[.,]\d+)?", raw)
    value = Decimal(match.group().replace(",", ".")) if match else None
    return value if value is not None and value <= 100 else None


# ---------------------------------------------------------------- dates
def _date(year: int, month: int, day: int) -> dt.date | None:
    if year < 100:
        year += 2000
    try:
        return dt.date(year, month, day)
    except ValueError:
        return None


def _numeric_parts(raw: str) -> tuple[int, int, int, str] | None:
    match = re.fullmatch(r"(\d{1,2})([./-])(\d{1,2})\2(\d{4}|\d{2})", raw.strip())
    return (int(match[1]), int(match[3]), int(match[4]), match[2]) if match else None


def day_first_hint(values: list[str | None]) -> bool | None:
    """If another date in the document can be read only one way, use that order."""
    for raw in values:
        parts = _numeric_parts(raw) if raw else None
        if parts and parts[0] > 12 >= parts[1]:
            return True
        if parts and parts[1] > 12 >= parts[0]:
            return False
    return None


def parse_date(raw: str | None, day_first: bool | None = None, fallback: bool = True) -> tuple[dt.date | None, bool]:
    """Return (date, ambiguous). ``fallback`` is the order used when nothing settles it."""
    if not raw or not raw.strip():
        return None, False
    text = raw.strip().rstrip(".")
    match = re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:T.*)?", text)
    if match:
        return _date(int(match[1]), int(match[2]), int(match[3])), False
    parts = _numeric_parts(text)
    if parts:
        a, b, year, separator = parts
        if a > 12 or separator == ".":
            return _date(year, b, a), False
        if b > 12:
            return _date(year, a, b), False
        order = fallback if day_first is None else day_first
        value = _date(year, b, a) if order else _date(year, a, b)
        return value, day_first is None and a != b
    folded = _fold(text)
    match = re.fullmatch(r"(?:[a-z]+,\s*)?(\d{1,2})(?:st|nd|rd|th|er|\.)?[\s-]+([a-z]+)\.?,?[\s-]+(\d{4}|\d{2})", folded)
    if match and match[2] in _MONTHS:
        return _date(int(match[3]), _MONTHS[match[2]], int(match[1])), False
    match = re.fullmatch(r"(?:[a-z]+,\s*)?([a-z]+)\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})", folded)
    if match and match[1] in _MONTHS:
        return _date(int(match[3]), _MONTHS[match[1]], int(match[2])), False
    return None, False


# ---------------------------------------------------------------- whole invoice
def _text(raw: str | None, limit: int = 500) -> str | None:
    if raw is None:
        return None
    cleaned = " ".join(raw.split())
    return cleaned[:limit] or None


def normalize(raw: RawInvoice) -> tuple[Invoice, list[Issue]]:
    issues: list[Issue] = []

    def add(code, severity, field, message, found=None):
        issues.append(Issue(code=code, severity=severity, field=field, message=message, found=found))

    amounts = [raw.subtotal, raw.discount, raw.shipping, raw.total_amount]
    amounts += [t.amount for t in raw.taxes]
    amounts += [v for i in raw.line_items for v in (i.unit_price, i.line_total)]
    mark = decimal_mark(amounts)

    def number(field, value, reader=parse_number):
        parsed, ambiguous = reader(value, mark)
        if value and value.strip() and parsed is None:
            add("UNREADABLE_NUMBER", "error", field, f"“{value}” could not be read as a number.", value)
        elif parsed is not None and (abs(parsed) >= Decimal("1e12") or parsed.as_tuple().exponent < -6):
            add("UNREADABLE_NUMBER", "error", field, f"“{value}” is outside the supported range.", value)
            return None
        elif ambiguous:
            add("AMBIGUOUS_NUMBER", "warning", field, f"“{value}” could use a thousands separator or a decimal point.", value)
        return parsed

    currency, assumed = parse_currency(raw.currency)
    if raw.currency and raw.currency.strip() and currency is None:
        add("UNKNOWN_CURRENCY", "error", "currency", f"“{raw.currency}” is not a known currency.", raw.currency)
    if assumed:
        add("CURRENCY_ASSUMED", "warning", "currency",
            f"Only “{raw.currency}” is printed, and several currencies use that symbol. {currency} was assumed.",
            raw.currency)  # fmt: skip

    dates = {}
    hint = day_first_hint([raw.invoice_date, raw.due_date])
    for field in ("invoice_date", "due_date"):
        value = getattr(raw, field)
        dates[field], ambiguous = parse_date(value, hint, fallback=currency != "USD")
        if value and value.strip() and dates[field] is None:
            add("UNREADABLE_DATE", "error", field, f"“{value}” could not be read as a date.", value)
        elif ambiguous:
            add("AMBIGUOUS_DATE", "warning", field,
                f"“{value}” can be read day-first or month-first. It was read as {dates[field]:%d %B %Y}.",
                value)  # fmt: skip

    items = [
        LineItem(
            description=_text(item.description),
            quantity=number(f"line_items.{n}.quantity", item.quantity, parse_quantity),
            unit_price=number(f"line_items.{n}.unit_price", item.unit_price),
            line_total=number(f"line_items.{n}.line_total", item.line_total),
        )
        for n, item in enumerate(raw.line_items)
    ]

    taxes = [(parse_rate(t.rate), number("tax", t.amount)) for t in raw.taxes]
    tax = sum((a for _, a in taxes if a is not None), Decimal(0)) if any(a is not None for _, a in taxes) else None
    discount = number("discount", raw.discount)

    invoice = Invoice(
        invoice_number=_text(raw.invoice_number),
        supplier_name=_text(raw.supplier_name),
        supplier_address=_text(raw.supplier_address),
        customer_name=_text(raw.customer_name),
        invoice_date=dates["invoice_date"],
        due_date=dates["due_date"],
        currency=currency,
        subtotal=number("subtotal", raw.subtotal),
        discount=abs(discount) if discount is not None else None,
        tax_rate=_combined_rate(taxes),
        tax=tax,
        shipping=number("shipping", raw.shipping),
        total_amount=number("total_amount", raw.total_amount),
        tax_inclusive=raw.tax_inclusive,
        line_items=items,
    )
    return invoice, issues


def _combined_rate(taxes: list[tuple[Decimal | None, Decimal | None]]) -> Decimal | None:
    """One rate for the invoice, or None when taxes apply to different amounts."""
    if not taxes or any(rate is None or amount is None for rate, amount in taxes):
        return None
    if len(taxes) == 1:
        return taxes[0][0]
    if any(rate == 0 for rate, _ in taxes):
        return None
    bases = [amount / (rate / 100) for rate, amount in taxes]
    # Cent rounding on each tax moves the implied base by up to 0.5 / rate.
    slack = sum(Decimal("0.6") / rate for rate, _ in taxes)
    return sum(rate for rate, _ in taxes) if max(bases) - min(bases) <= slack else None

import csv
import datetime as dt
import io

import pytest
from openpyxl import load_workbook

from docextract.exports import csv_safe


def workbook(response):
    assert response.status_code == 200, response.text
    return load_workbook(io.BytesIO(response.content))


def rows(sheet):
    header, *body = sheet.iter_rows(values_only=True)
    return [dict(zip(header, r, strict=True)) for r in body]


def approve(api, name, **body):
    doc = api.add(name)
    assert api.post(f"/api/documents/{doc['id']}/approve", body).status_code == 200
    return doc


def read_csv(response):
    assert response.content.startswith(b"\xef\xbb\xbf")
    return list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))


def test_only_approved_records_are_exported_by_default(api):
    approve(api, "01-harborline-clean-usd.pdf")
    api.add("03-thornbury-discount-gbp.pdf")
    book = workbook(api.http.get("/api/export"))
    assert [r["Invoice number"] for r in rows(book["Invoice summaries"])] == ["HOS-2026-0141"]
    everything = workbook(api.http.get("/api/export?include_unapproved=true"))
    assert {r["Status"] for r in rows(everything["Invoice summaries"])} == {"Approved", "Needs review"}


def test_nothing_to_export(api):
    doc = api.add("01-harborline-clean-usd.pdf")
    assert api.http.get("/api/export").json()["error"]["code"] == "nothing_to_export"
    assert api.http.get(f"/api/export?document={doc['id']}").status_code == 409


def test_workbook_sheets_types_and_format(api):
    approve(api, "06-blackfen-wrong-total-gbp.pdf", accept_errors=True)
    approve(api, "10-minato-tax-inclusive-jpy.pdf")
    book = workbook(api.http.get("/api/export"))
    assert book.sheetnames == ["Invoice summaries", "Invoice line items", "Validation report"]
    first, second = rows(book["Invoice summaries"])
    assert first["Total"] == 1760.40 and isinstance(first["Total"], float)
    assert first["Invoice date"] == dt.datetime(2026, 6, 2)
    assert first["Discount"] is None  # missing stays empty, not zero
    assert second["Tax included in prices"] == "Yes"
    lines = rows(book["Invoice line items"])
    assert len(lines) == 6 and lines[0]["Quantity"] == 18
    assert [r["Check"] for r in rows(book["Validation report"])][0] == "Total mismatch"

    sheet = book["Invoice summaries"]
    assert sheet["A1"].font.bold and sheet.freeze_panes == "B2" and sheet.auto_filter.ref
    total = [c.value for c in sheet[1]].index("Total") + 1
    assert sheet.cell(2, total).number_format == "#,##0.00"
    assert sheet.cell(3, total).number_format == "#,##0"
    assert all(d.width >= 10 for d in sheet.column_dimensions.values())


def test_single_and_batch_selection(api):
    one = approve(api, "01-harborline-clean-usd.pdf")
    two = approve(api, "03-thornbury-discount-gbp.pdf")
    approve(api, "11-lumen-reverse-charge-eur.pdf")
    single = workbook(api.http.get(f"/api/export?document={one['id']}"))
    assert len(rows(single["Invoice summaries"])) == 1
    batch = workbook(api.http.get(f"/api/export?document={one['id']}&document={two['id']}"))
    assert len(rows(batch["Invoice summaries"])) == 2


def test_csv_sheets(api):
    approve(api, "02-kessler-german-eur.pdf")
    summary = read_csv(api.http.get("/api/export?format=csv&sheet=summary"))
    assert summary[0]["Total"] == "3751.59" and summary[0]["Invoice date"] == "2026-03-14"
    assert summary[0]["Discount"] == ""
    lines = read_csv(api.http.get("/api/export?format=csv&sheet=line_items"))
    assert lines[1]["Description"] == "Präzisionswelle 12 mm, gehärtet"
    assert read_csv(api.http.get("/api/export?format=csv&sheet=validation"))[0]["Severity"] == "Passed"


def test_formula_text_from_a_document_is_neutralised(api):
    approve(api, "12-quarry-hostile-aud.pdf")
    book = workbook(api.http.get("/api/export"))
    cell = book["Invoice line items"]["D3"]
    assert cell.value.startswith("=HYPERLINK") and cell.data_type == "s" and cell.quotePrefix
    formulas = [c for sheet in book for row in sheet.iter_rows() for c in row if c.data_type == "f"]
    assert formulas == []
    lines = read_csv(api.http.get("/api/export?format=csv&sheet=line_items"))
    assert lines[1]["Description"].startswith("'=HYPERLINK")


@pytest.mark.parametrize("text", ["=1+1", "+1", "-1+cmd", "@SUM(A1)", "\t=1", "\r=1", "  =1", "＝1+1", "|calc"])
def test_dangerous_prefixes(text):
    assert csv_safe(text).startswith("'")


def test_ordinary_values_are_unchanged():
    assert csv_safe("Acme = good") == "Acme = good"
    assert csv_safe(-5) == -5


def test_control_characters_do_not_break_the_workbook(api):
    doc = api.add("01-harborline-clean-usd.pdf")
    invoice = doc["invoice"] | {"customer_name": "Bad\x07Name"}
    api.http.put(f"/api/documents/{doc['id']}/invoice", json=invoice)
    api.post(f"/api/documents/{doc['id']}/approve")
    assert rows(workbook(api.http.get("/api/export"))["Invoice summaries"])[0]["Customer"] == "BadName"


def test_reviewer_corrections_are_named_in_the_export(api):
    doc = api.add("06-blackfen-wrong-total-gbp.pdf")
    api.http.put(f"/api/documents/{doc['id']}/invoice", json=doc["invoice"] | {"total_amount": "1670.40"})
    api.post(f"/api/documents/{doc['id']}/approve")
    row = rows(workbook(api.http.get("/api/export"))["Invoice summaries"])[0]
    assert (row["Total"], row["Corrected by reviewer"]) == (1670.40, "Total amount")

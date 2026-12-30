from __future__ import annotations

import io
import time
from pathlib import Path

import pymupdf
import pytest
from fastapi.testclient import TestClient

from docextract.app import create_app
from docextract.config import PROJECT_ROOT, Settings
from docextract.models import RawInvoice, RawLineItem, RawTax

INVOICES = PROJECT_ROOT / "samples" / "invoices"
HEADERS = {"X-DocExtract": "1"}


def make_pdf(lines=("Invoice number: T-1",), pages: int = 1, **save) -> bytes:
    doc = pymupdf.open()
    for _ in range(pages):
        page = doc.new_page()
        for n, line in enumerate(lines):
            page.insert_text((50, 60 + 18 * n), line)
    return doc.tobytes(**save)


def raw_invoice(**changes) -> RawInvoice:
    values = dict(
        invoice_number="T-1", supplier_name="Acme Test Ltd", supplier_address="1 Test Road", customer_name="Buyer Co",
        invoice_date="2026-03-20", due_date="2026-04-20", currency="USD", subtotal="100.00", discount=None,
        taxes=[RawTax(label="Tax 10%", rate="10%", amount="10.00")], shipping=None, total_amount="110.00",
        tax_inclusive=False, line_items=[RawLineItem(description="Widget", quantity="4", unit_price="25.00", line_total="100.00")],
    )  # fmt: skip
    return RawInvoice(**(values | changes))


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(data_dir=tmp_path / "data", allowed_hosts=("testserver",))


class Api:
    """A small client for the HTTP API that waits for background processing."""

    def __init__(self, client: TestClient):
        self.http = client

    def upload(self, *files: tuple[str, bytes]):
        parts = [("files", (name, io.BytesIO(data), "application/pdf")) for name, data in files]
        return self.http.post("/api/documents", files=parts)

    def add(self, name: str, data: bytes | None = None) -> dict:
        data = data if data is not None else (INVOICES / name).read_bytes()
        result = self.upload((name, data)).json()["results"][0]
        assert "id" in result, result
        return self.wait(result["id"])

    def wait(self, doc_id: str) -> dict:
        for _ in range(300):
            doc = self.http.get(f"/api/documents/{doc_id}").json()
            if doc["status"] not in ("queued", "processing"):
                return doc
            time.sleep(0.05)
        raise AssertionError("processing did not finish")

    def post(self, path: str, body=None):
        return self.http.post(path, json=body or {})


@pytest.fixture
def make_api():
    clients = []

    def build(settings: Settings, engine=None) -> Api:
        from docextract.service import Service

        client = TestClient(create_app(settings, Service(settings, engine)), headers=HEADERS)
        client.__enter__()
        clients.append(client)
        return Api(client)

    yield build
    for client in clients:
        client.__exit__(None, None, None)


@pytest.fixture
def api(make_api, settings) -> Api:
    return make_api(settings)


@pytest.fixture
def sample() -> Path:
    return INVOICES / "01-harborline-clean-usd.pdf"

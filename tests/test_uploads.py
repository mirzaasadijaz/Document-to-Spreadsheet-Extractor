import dataclasses

import pymupdf
import pytest
from conftest import make_pdf

from docextract import pdf
from docextract.config import PROJECT_ROOT


def error_of(api, name, data):
    return api.upload((name, data)).json()["results"][0]["error"]["code"]


def test_accepts_single_and_multiple_files(api, sample):
    data = sample.read_bytes()
    results = api.upload(("a.pdf", data), ("b.pdf", make_pdf())).json()["results"]
    assert [r["filename"] for r in results] == ["a.pdf", "b.pdf"]
    assert all("id" in r for r in results)


@pytest.mark.parametrize(
    ("name", "data", "code"),
    [
        ("notes.txt", b"%PDF-1.7 pretend", "file_type"),
        ("image.pdf", b"\x89PNG\r\n\x1a\n" + b"0" * 200, "file_type"),
        ("empty.pdf", b"", "empty"),
        ("broken.pdf", b"%PDF-1.7\n" + b"garbage " * 50, "corrupt"),
    ],
)
def test_rejects_bad_files_and_keeps_nothing(api, settings, name, data, code):
    assert error_of(api, name, data) == code
    assert list((settings.data_dir / "documents").iterdir()) == []
    assert api.http.get("/api/documents").json()["documents"] == []


def test_rejects_encrypted_pdf(api):
    locked = make_pdf(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="secret", owner_pw="owner")
    assert error_of(api, "locked.pdf", locked) == "encrypted"


def test_one_bad_file_does_not_block_the_others(api):
    results = api.upload(("bad.pdf", b"nope"), ("good.pdf", make_pdf())).json()["results"]
    assert "error" in results[0] and "id" in results[1]


def test_limits(make_api, settings):
    api = make_api(dataclasses.replace(settings, max_file_mb=1, max_pages=2, max_files_per_upload=2, max_documents=1))
    assert error_of(api, "big.pdf", make_pdf() + b"0" * 1024 * 1024) == "file_size"
    assert error_of(api, "long.pdf", make_pdf(pages=3)) == "page_count"
    assert api.upload(*[(f"{n}.pdf", make_pdf()) for n in range(3)]).status_code == 422
    assert api.upload(("huge.pdf", b"0" * 4 * 1024 * 1024)).status_code == 413
    assert "id" in api.upload(("ok.pdf", make_pdf())).json()["results"][0]
    assert error_of(api, "extra.pdf", make_pdf()) == "storage_full"


def test_body_limit_applies_without_content_length(make_api, settings):
    api = make_api(dataclasses.replace(settings, max_file_mb=1, max_files_per_upload=1))
    chunks = (b"0" * 65536 for _ in range(60))
    response = api.http.post("/api/documents", content=chunks, headers={"Content-Type": "multipart/form-data; boundary=x"})
    assert response.status_code in (400, 413)
    assert api.http.get("/healthz").status_code == 200


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("../../etc/passwd.pdf", "passwd.pdf"),
        ("C:\\Users\\me\\bill.pdf", "bill.pdf"),
        ("a\x00b\n.pdf", "ab.pdf"),
        ("\u202egnp.pdf", "gnp.pdf"),
        (None, "document.pdf"),
    ],
)
def test_file_names_are_cleaned(given, expected):
    assert pdf.safe_filename(given) == expected


def test_long_names_keep_their_suffix():
    assert pdf.safe_filename("x" * 300 + ".pdf").endswith(".pdf")
    assert len(pdf.safe_filename("x" * 300 + ".pdf")) <= 120


def test_scanned_pdf_is_reported_as_unsupported(api):
    doc = api.add("scan.pdf", (PROJECT_ROOT / "samples/unsupported/scanned-invoice.pdf").read_bytes())
    assert doc["status"] == "unsupported"
    assert "scanned" in doc["error_message"] and "OCR" in doc["error_message"]


def test_pdf_without_text_is_unsupported(api):
    assert api.add("blank.pdf", make_pdf(lines=()))["status"] == "unsupported"


def test_parse_reads_words_and_pages(settings, sample):
    parsed = pdf.parse(sample, settings)
    assert len(parsed.pages) == 1
    assert "HOS-2026-0141" in [w.text for w in parsed.words]
    assert parsed.metadata["author"] == "DocExtract fictional sample"


def test_too_much_text_is_refused_not_cut(settings, sample):
    with pytest.raises(pdf.DocumentError) as caught:
        pdf.parse(sample, dataclasses.replace(settings, max_text_chars=50))
    assert caught.value.code == "too_much_text"


def test_slow_pdf_times_out(settings, sample, monkeypatch, tmp_path):
    worker = tmp_path / "slow.py"
    worker.write_text("import time; time.sleep(30)")
    monkeypatch.setattr(pdf, "WORKER", worker)
    with pytest.raises(pdf.DocumentError) as caught:
        pdf.inspect(sample, dataclasses.replace(settings, pdf_timeout_seconds=1))
    assert caught.value.code == "timeout"


def test_worker_does_not_receive_secrets(settings, sample, monkeypatch, tmp_path):
    worker = tmp_path / "env.py"
    worker.write_text("import os, json; print(json.dumps({'page_count': 1, 'keys': list(os.environ)}))")
    monkeypatch.setattr(pdf, "WORKER", worker)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-secret")
    assert b"ANTHROPIC" not in pdf._run(settings, "inspect", str(sample))

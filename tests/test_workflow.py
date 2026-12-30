"""Review, approval, duplicates, deletion and access rules through the HTTP API."""

import dataclasses
import sqlite3

from conftest import make_pdf, raw_invoice

from docextract.extraction import ExtractionError

CLEAN, WRONG_TOTAL, COPY = "01-harborline-clean-usd.pdf", "06-blackfen-wrong-total-gbp.pdf", "08-harborline-duplicate-usd.pdf"


class ScriptedEngine:
    name, simulated = "Scripted", True

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)

    def extract(self, parsed):
        outcome = self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def test_clean_invoice_can_be_approved_and_reopened(api):
    doc = api.add(CLEAN)
    assert (doc["status"], doc["errors"], doc["simulated"]) == ("needs_review", 0, True)
    assert api.post(f"/api/documents/{doc['id']}/approve").json()["status"] == "approved"
    assert api.post(f"/api/documents/{doc['id']}/reopen").json()["status"] == "needs_review"


def test_errors_block_approval_until_corrected_or_accepted(api):
    doc = api.add(WRONG_TOTAL)
    path = f"/api/documents/{doc['id']}"
    refused = api.post(f"{path}/approve")
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "has_errors"

    accepted = api.post(f"{path}/approve", {"accept_errors": True}).json()
    assert accepted["status"] == "approved" and "accepted" in accepted["note"]

    corrected = api.http.put(f"{path}/invoice", json=doc["invoice"] | {"total_amount": "1670.40"}).json()
    assert corrected["status"] == "needs_review"  # an edit withdraws the approval
    assert corrected["errors"] == 0 and corrected["edited"] == ["total_amount"]
    assert api.post(f"{path}/approve").json()["status"] == "approved"


def test_line_items_can_be_corrected(api):
    doc = api.add("07-ostrava-wrong-line-eur.pdf")
    invoice = doc["invoice"]
    invoice["line_items"][1]["line_total"] = "189.00"
    invoice |= {"subtotal": "783.00", "tax": "164.43", "total_amount": "947.43"}
    saved = api.http.put(f"/api/documents/{doc['id']}/invoice", json=invoice).json()
    assert saved["errors"] == 0
    assert "line_items.1.line_total" in saved["edited"]


def test_invalid_edits_name_the_field(api):
    doc = api.add(CLEAN)
    bad = doc["invoice"] | {"total_amount": "lots", "currency": "XXXX"}
    response = api.http.put(f"/api/documents/{doc['id']}/invoice", json=bad)
    assert response.status_code == 422
    assert set(response.json()["error"]["fields"]) == {"total_amount", "currency"}


def test_rejected_record(api):
    doc = api.add(CLEAN)
    rejected = api.post(f"/api/documents/{doc['id']}/reject", {"reason": "Wrong company"}).json()
    assert (rejected["status"], rejected["note"]) == ("rejected", "Wrong company")
    assert api.http.get("/api/export").status_code == 409


def test_duplicate_is_flagged_only_on_the_later_copy(api):
    first, second = api.add(CLEAN), api.add(COPY)
    issue = next(i for i in second["issues"] if i["code"] == "DUPLICATE_INVOICE")
    assert issue["related_id"] == first["id"]
    assert api.wait(first["id"])["errors"] == 0
    api.http.delete(f"/api/documents/{first['id']}")
    assert api.wait(second["id"])["errors"] == 0


def test_same_file_twice(api):
    api.add(CLEAN)
    assert "DUPLICATE_FILE" in {i["code"] for i in api.add(CLEAN)["issues"]}


def test_reprocess_replaces_edits(api):
    doc = api.add(CLEAN)
    path = f"/api/documents/{doc['id']}"
    api.http.put(f"{path}/invoice", json=doc["invoice"] | {"customer_name": "Edited"})
    assert api.post(f"{path}/reprocess").status_code == 202
    again = api.wait(doc["id"])
    assert again["invoice"] == doc["invoice"] and again["edited"] == []


def test_provider_failure_then_retry(make_api, settings):
    engine = ScriptedEngine(ExtractionError("provider_timeout", "The AI provider took too long."), raw_invoice())
    api = make_api(settings, engine)
    doc = api.add("x.pdf", make_pdf(["Invoice T-1 for testing the retry"]))
    assert (doc["status"], doc["error_message"]) == ("failed", "The AI provider took too long.")
    assert api.post(f"/api/documents/{doc['id']}/approve").status_code == 409
    api.post(f"/api/documents/{doc['id']}/reprocess")
    assert api.wait(doc["id"])["status"] == "needs_review"


def test_unexpected_errors_do_not_leak(make_api, settings):
    api = make_api(settings, ScriptedEngine(RuntimeError("/secret/path sk-live-123")))
    doc = api.add("x.pdf", make_pdf(["Invoice T-1 for testing failures"]))
    assert doc["status"] == "failed"
    assert "secret" not in str(doc) and "sk-live" not in str(doc)


def test_delete_removes_file_record_and_name(api, settings):
    doc = api.add(CLEAN)
    stored = settings.data_dir / "documents" / f"{doc['id']}.pdf"
    assert stored.exists() and stored.stat().st_mode & 0o077 == 0
    assert api.http.get(f"/api/documents/{doc['id']}/pages/0.png").content.startswith(b"\x89PNG")
    api.http.delete(f"/api/documents/{doc['id']}")
    assert not stored.exists()
    assert api.http.get(f"/api/documents/{doc['id']}").status_code == 404
    assert api.http.get(f"/api/documents/{doc['id']}/pages/0.png").status_code == 404
    assert "harborline" not in str(api.http.get("/api/events").json())
    assert b"Harborline" not in (settings.data_dir / "docextract.db").read_bytes()


def test_originals_expire_but_records_stay(api, settings):
    doc = api.add(CLEAN)
    store = api.http.app.state.service.store
    assert store.purge_files(older_than_hours=1) == 0
    with sqlite3.connect(settings.data_dir / "docextract.db") as db:
        db.execute("UPDATE documents SET created_at = '2020-01-01T00:00:00.000+00:00'")
    assert store.purge_files(older_than_hours=1) == 1
    assert list(store.files.iterdir()) == []
    kept = api.wait(doc["id"])
    assert kept["file_present"] is False and kept["invoice_number"] == "HOS-2026-0141"
    assert api.http.get(f"/api/documents/{doc['id']}/pages/0.png").status_code == 410
    assert api.post(f"/api/documents/{doc['id']}/reprocess").status_code == 410


def test_interrupted_work_resumes_after_restart(make_api, settings):
    first = make_api(settings)
    doc = first.add(CLEAN)
    first.http.app.state.service.store.update(doc["id"], status="processing", stage="extracting", invoice=None)
    assert make_api(settings).wait(doc["id"])["status"] == "needs_review"


def test_samples_load_once(api):
    ids = api.http.post("/api/samples").json()["ids"]
    assert len(ids) == 12
    for doc_id in ids:
        assert api.wait(doc_id)["status"] == "needs_review"
    assert api.http.post("/api/samples").json()["ids"] == []


# ---------------------------------------------------------------- access
def test_requests_from_other_sites_are_refused(api):
    assert api.http.post("/api/samples", headers={"X-DocExtract": ""}).status_code == 403
    assert api.http.get("/api/meta", headers={"Host": "evil.example"}).status_code == 400


def test_access_token(make_api, settings):
    api = make_api(dataclasses.replace(settings, access_token="correct-horse-battery"))
    assert api.http.get("/api/documents").status_code == 401
    assert api.http.get("/healthz").status_code == 200
    assert api.http.get("/api/documents", cookies={"docextract_session": "9999999999.forged"}).status_code == 401
    api.http.cookies.clear()
    assert api.post("/api/session", {"token": "wrong"}).status_code == 401
    signed_in = api.post("/api/session", {"token": "correct-horse-battery"})
    assert signed_in.status_code == 200
    assert "HttpOnly" in signed_in.headers["set-cookie"] and "samesite=strict" in signed_in.headers["set-cookie"].lower()
    assert api.http.get("/api/documents").status_code == 200


def test_token_guessing_is_throttled(make_api, settings):
    api = make_api(dataclasses.replace(settings, access_token="correct-horse-battery"))
    answers = [api.post("/api/session", {"token": "wrong"}).status_code for _ in range(11)]
    assert answers[-1] == 429


def test_security_headers(api):
    headers = api.http.get("/").headers
    assert "default-src 'none'" in headers["content-security-policy"]
    assert headers["x-content-type-options"] == "nosniff"
    assert api.http.get("/openapi.json").status_code == 404

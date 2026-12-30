"""The workflow: upload, process, review, decide."""

from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
import uuid
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from typing import BinaryIO

from . import evidence, pdf
from .config import Settings
from .extraction import Engine, ExtractionError, build_engine
from .models import HEADER_FIELDS, LINE_FIELDS, Invoice, Issue
from .normalize import normalize
from .pdf import DocumentError
from .storage import REVIEWABLE, Record, Store, now
from .validation import Known, all_issues

log = logging.getLogger(__name__)

STATUSES = ("queued", "processing", "needs_review", "approved", "rejected", "unsupported", "failed")


class WorkflowError(Exception):
    def __init__(self, code: str, message: str, status: int = 409):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def changed_fields(original: Invoice, current: Invoice) -> list[str]:
    """Paths that a person changed after extraction."""
    changed = [f for f in HEADER_FIELDS if getattr(original, f) != getattr(current, f)]
    before, after = original.line_items, current.line_items
    for n in range(max(len(before), len(after))):
        if n >= len(before) or n >= len(after):
            changed.append(f"line_items.{n}")
            continue
        changed += [f"line_items.{n}.{f}" for f in LINE_FIELDS if getattr(before[n], f) != getattr(after[n], f)]
    return changed


class Service:
    def __init__(self, settings: Settings, engine: Engine | None = None):
        self.settings = settings
        self.store = Store(settings.data_dir)
        self.engine = engine or build_engine(settings)
        self._pool = ThreadPoolExecutor(settings.workers, thread_name_prefix="docextract")
        self._upload_lock = threading.Lock()
        self._stop = threading.Event()
        self._previews: OrderedDict[tuple[str, int], bytes] = OrderedDict()
        self._preview_lock = threading.Lock()

    # ------------------------------------------------------------ lifecycle
    def start(self) -> None:
        for record in self.store.all():  # work interrupted by a restart
            if record.status in ("queued", "processing"):
                self.store.update(record.id, status="queued", stage=None)
                self._pool.submit(self.process, record.id)
        threading.Thread(target=self._housekeeping, daemon=True, name="docextract-retention").start()

    def stop(self) -> None:
        self._stop.set()
        self._pool.shutdown(wait=True, cancel_futures=True)

    def _housekeeping(self) -> None:
        while True:
            try:
                self.store.purge_files(self.settings.retention_hours)
            except Exception:
                log.exception("retention cleanup failed")
            if self._stop.wait(600):
                return

    # ------------------------------------------------------------ intake
    def add_upload(self, filename: str | None, stream: BinaryIO, is_sample: bool = False) -> str:
        """Check one file, store it privately and queue it. Returns the new id."""
        name = pdf.safe_filename(filename)
        doc_id = uuid.uuid4().hex
        part = self.store.files / f"{doc_id}.part"
        digest, size, head = hashlib.sha256(), 0, b""
        try:
            descriptor = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as out:
                while chunk := stream.read(1 << 16):
                    head = head or chunk
                    size += len(chunk)
                    if size > self.settings.max_file_bytes:
                        break
                    digest.update(chunk)
                    out.write(chunk)
            pdf.check_upload(name, head, size, self.settings)
            pages = pdf.inspect(part, self.settings)
            with self._upload_lock:
                if self.store.count() >= self.settings.max_documents:
                    raise DocumentError("storage_full", "The document limit is reached. Delete some documents first.")
                part.rename(self.store.path(doc_id))
                self.store.add(
                    doc_id=doc_id, filename=name, sha256=digest.hexdigest(), size=size,
                    page_count=pages, is_sample=is_sample,
                )  # fmt: skip
        finally:
            part.unlink(missing_ok=True)
        self._pool.submit(self.process, doc_id)
        return doc_id

    def load_samples(self) -> list[str]:
        ids = []
        present = {r.sha256 for r in self.store.all()}
        for path in sorted((self.settings.samples_dir / "invoices").glob("*.pdf")):
            if hashlib.sha256(path.read_bytes()).hexdigest() in present:
                continue
            with path.open("rb") as stream:
                ids.append(self.add_upload(path.name, stream, is_sample=True))
        return ids

    # ------------------------------------------------------------ processing
    def process(self, doc_id: str) -> None:
        if not self.store.update(doc_id, only_if=["queued"], status="processing", stage="reading"):
            return
        record = self.store.get(doc_id)
        started = time.perf_counter()
        try:
            parsed = pdf.parse(self.store.path(doc_id), self.settings)
            self.store.update(doc_id, stage="extracting")
            raw = self.engine.extract(parsed)
            self.store.update(doc_id, stage="validating")
            invoice, issues = normalize(raw)
            boxes, unprinted = evidence.collect(raw, parsed)
            issues += unprinted + evidence.document_issues(parsed)
            values = dict(
                status="needs_review", stage=None, engine=self.engine.name, simulated=int(self.engine.simulated),
                extracted=invoice, invoice=invoice, extraction_issues=issues, evidence=boxes,
                error_code=None, error_message=None,
            )  # fmt: skip
            action, detail = "extracted", self.engine.name
        except (DocumentError, ExtractionError) as error:
            unsupported = getattr(error, "unsupported", False)
            values = dict(
                status="unsupported" if unsupported else "failed",
                stage=None, error_code=error.code, error_message=error.message,
            )  # fmt: skip
            action, detail = values["status"], error.message
        except Exception:
            # Details go to the server log only; they may contain document text or paths.
            log.exception("processing failed for %s", doc_id)
            values = dict(
                status="failed", stage=None, error_code="internal",
                error_message="Something went wrong while processing this document. Try again.",
            )  # fmt: skip
            action, detail = "failed", values["error_message"]
        values["processing_ms"] = int((time.perf_counter() - started) * 1000)
        # The document may have been deleted meanwhile; then there is nothing to record.
        if self.store.update(doc_id, only_if=["processing"], **values):
            self.store.log(action, doc_id, record.filename, detail)

    # ------------------------------------------------------------ reading
    def require(self, doc_id: str) -> Record:
        record = self.store.get(doc_id)
        if record is None:
            raise WorkflowError("not_found", "This document does not exist or was deleted.", 404)
        return record

    def with_issues(self, records: list[Record] | None = None) -> list[tuple[Record, list[Issue]]]:
        """Pair every record with its current issues.

        Issues are worked out on reading, so deleting or rejecting one invoice
        clears the duplicate flag on another.
        """
        earlier: list[Known] = []
        result = []
        for record in self.store.all() if records is None else records:
            issues: list[Issue] = []
            if record.invoice is not None and record.status in REVIEWABLE:
                issues = all_issues(
                    record.invoice, record.extracted or record.invoice, record.extraction_issues, record.sha256, earlier
                )
                if record.status != "rejected":
                    earlier.append(Known(record.id, record.filename, record.sha256, record.invoice))
            result.append((record, issues))
        return result

    def issues_for(self, doc_id: str) -> list[Issue]:
        return next((issues for record, issues in self.with_issues() if record.id == doc_id), [])

    def preview(self, doc_id: str, page: int) -> bytes:
        record = self.require(doc_id)
        if not record.file_present:
            raise WorkflowError("file_expired", "The original PDF was removed after the retention period.", 410)
        cache_key = (doc_id, page)
        with self._preview_lock:
            if cache_key in self._previews:
                self._previews.move_to_end(cache_key)
                return self._previews[cache_key]
        image = pdf.render_page(self.store.path(doc_id), page, self.settings)
        with self._preview_lock:
            self._previews[cache_key] = image
            while len(self._previews) > 40:
                self._previews.popitem(last=False)
        return image

    # ------------------------------------------------------------ review
    def _reviewable(self, doc_id: str) -> Record:
        record = self.require(doc_id)
        if record.status not in REVIEWABLE or record.invoice is None:
            raise WorkflowError("not_ready", "This document has no extracted record to review.")
        return record

    def save(self, doc_id: str, invoice: Invoice) -> None:
        record = self._reviewable(doc_id)
        if invoice == record.invoice:
            return
        # An edit always needs a fresh decision.
        if not self.store.update(
            doc_id, only_if=REVIEWABLE, invoice=invoice, status="needs_review", decided_at=None, note=None
        ):
            raise WorkflowError("changed", "This document changed in the meantime. Reload it.")
        self.store.log("edited", doc_id, record.filename, ", ".join(changed_fields(record.invoice, invoice))[:300])

    def approve(self, doc_id: str, accept_errors: bool = False) -> None:
        record = self._reviewable(doc_id)
        errors = [i for i in self.issues_for(doc_id) if i.severity == "error"]
        if errors and not accept_errors:
            raise WorkflowError(
                "has_errors", f"This record still has {len(errors)} validation error{'s' if len(errors) > 1 else ''}."
            )
        note = f"Approved with {len(errors)} validation error(s) accepted" if errors else None
        self._decide(record, "approved", note)

    def reject(self, doc_id: str, reason: str | None = None) -> None:
        self._decide(self._reviewable(doc_id), "rejected", (reason or "").strip()[:300] or None)

    def reopen(self, doc_id: str) -> None:
        record = self._reviewable(doc_id)
        self.store.update(doc_id, only_if=REVIEWABLE, status="needs_review", decided_at=None, note=None)
        self.store.log("reopened", doc_id, record.filename)

    def _decide(self, record: Record, status: str, note: str | None) -> None:
        if not self.store.update(record.id, only_if=REVIEWABLE, status=status, decided_at=now(), note=note):
            raise WorkflowError("changed", "This document changed in the meantime. Reload it.")
        self.store.log(status, record.id, record.filename, note)

    def reprocess(self, doc_id: str) -> None:
        record = self.require(doc_id)
        if not record.file_present:
            raise WorkflowError("file_expired", "The original PDF was removed after the retention period.", 410)
        if not self.store.update(
            doc_id, only_if=[*REVIEWABLE, "failed", "unsupported"], status="queued", stage=None,
            invoice=None, extracted=None, extraction_issues=[], evidence={}, decided_at=None, note=None,
            error_code=None, error_message=None,
        ):  # fmt: skip
            raise WorkflowError("busy", "This document is already being processed.")
        self.store.log("reprocessed", doc_id, record.filename)
        self._pool.submit(self.process, doc_id)

    def delete(self, doc_id: str) -> None:
        self.require(doc_id)
        self.store.delete(doc_id)
        with self._preview_lock:
            for cache_key in [k for k in self._previews if k[0] == doc_id]:
                del self._previews[cache_key]
        self.store.log("deleted")

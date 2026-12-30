"""SQLite records and private PDF files.

SQLite holds the extracted fields and the activity log. PDFs live in a folder
with generated names, readable only by the app's user, and are removed after
the retention period.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
import threading
from collections.abc import Iterable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .models import Invoice, Issue

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    filename TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    size INTEGER NOT NULL,
    page_count INTEGER NOT NULL,
    is_sample INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    stage TEXT,
    error_code TEXT,
    error_message TEXT,
    engine TEXT,
    simulated INTEGER,
    extracted TEXT,
    invoice TEXT,
    extraction_issues TEXT,
    evidence TEXT,
    processing_ms INTEGER,
    file_present INTEGER NOT NULL DEFAULT 1,
    note TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    decided_at TEXT
);
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    document_id TEXT,
    filename TEXT,
    action TEXT NOT NULL,
    detail TEXT
);
"""

ACTIVE = ("queued", "processing")
REVIEWABLE = ("needs_review", "approved", "rejected")


def now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="milliseconds")


@dataclass
class Record:
    seq: int
    id: str
    filename: str
    sha256: str
    size: int
    page_count: int
    is_sample: bool
    status: str
    stage: str | None
    error_code: str | None
    error_message: str | None
    engine: str | None
    simulated: bool | None
    extracted: Invoice | None
    invoice: Invoice | None
    extraction_issues: list[Issue]
    evidence: dict
    processing_ms: int | None
    file_present: bool
    note: str | None
    created_at: str
    updated_at: str
    decided_at: str | None


def _record(row: sqlite3.Row) -> Record:
    data = dict(row)
    for name in ("extracted", "invoice"):
        data[name] = Invoice.model_validate_json(data[name]) if data[name] else None
    data["extraction_issues"] = [Issue(**i) for i in json.loads(data["extraction_issues"] or "[]")]
    data["evidence"] = json.loads(data["evidence"] or "{}")
    data["is_sample"], data["file_present"] = bool(data["is_sample"]), bool(data["file_present"])
    data["simulated"] = None if data["simulated"] is None else bool(data["simulated"])
    return Record(**data)


class Store:
    def __init__(self, data_dir: Path):
        self.files = data_dir / "documents"
        self.files.mkdir(parents=True, exist_ok=True)
        os.chmod(data_dir, 0o700)
        os.chmod(self.files, 0o700)
        self._path = data_dir / "docextract.db"
        self._write = threading.RLock()
        with self.connect() as db:
            db.executescript(SCHEMA)
        os.chmod(self._path, 0o600)
        for leftover in self.files.glob("*.part"):
            leftover.unlink(missing_ok=True)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self._path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA secure_delete = ON")  # overwrite deleted rows on disk
        try:
            with self._write, db:
                yield db
        finally:
            db.close()

    def path(self, doc_id: str) -> Path:
        return self.files / f"{doc_id}.pdf"

    # ------------------------------------------------------------ documents
    def add(self, *, doc_id, filename, sha256, size, page_count, is_sample=False) -> None:
        stamp = now()
        with self.connect() as db:
            db.execute(
                "INSERT INTO documents (id, filename, sha256, size, page_count, is_sample, status, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, ?)",
                (doc_id, filename, sha256, size, page_count, int(is_sample), stamp, stamp),
            )
        self.log("uploaded", doc_id, filename)

    def get(self, doc_id: str) -> Record | None:
        with self.connect() as db:
            row = db.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
        return _record(row) if row else None

    def all(self) -> list[Record]:
        """Every record, oldest first."""
        with self.connect() as db:
            rows = db.execute("SELECT * FROM documents ORDER BY seq").fetchall()
        return [_record(r) for r in rows]

    def count(self) -> int:
        with self.connect() as db:
            return db.execute("SELECT COUNT(*) FROM documents").fetchone()[0]

    def update(self, doc_id: str, only_if: Iterable[str] | None = None, **values) -> bool:
        """Change columns; with ``only_if``, only while the status is one of those."""
        for name, value in values.items():
            if isinstance(value, Invoice):
                values[name] = value.model_dump_json()
            elif isinstance(value, (list, dict)):
                if isinstance(value, list):
                    value = [v.model_dump() if isinstance(v, Issue) else v for v in value]
                values[name] = json.dumps(value)
        values["updated_at"] = now()
        columns = ", ".join(f"{name} = :{name}" for name in values)  # names come from code, never from input
        sql = f"UPDATE documents SET {columns} WHERE id = :_id"
        values["_id"] = doc_id
        if only_if is not None:
            states = list(only_if)
            sql += f" AND status IN ({', '.join(f':_s{n}' for n in range(len(states)))})"
            values |= {f"_s{n}": s for n, s in enumerate(states)}
        with self.connect() as db:
            return db.execute(sql, values).rowcount == 1

    def delete(self, doc_id: str) -> bool:
        with self.connect() as db:
            removed = db.execute("DELETE FROM documents WHERE id = ?", (doc_id,)).rowcount == 1
            # Forget the file name too; keep only the fact that something was deleted.
            db.execute("UPDATE events SET filename = NULL, detail = NULL, document_id = NULL WHERE document_id = ?", (doc_id,))
        self.path(doc_id).unlink(missing_ok=True)
        return removed

    def purge_files(self, older_than_hours: int) -> int:
        """Remove PDFs past the retention period. Extracted records stay."""
        limit = (dt.datetime.now(dt.UTC) - dt.timedelta(hours=older_than_hours)).isoformat(timespec="milliseconds")
        with self.connect() as db:
            rows = db.execute(
                "SELECT id, filename FROM documents WHERE file_present = 1 AND created_at < ?"
                " AND status NOT IN ('queued', 'processing')",
                (limit,),
            ).fetchall()
        for row in rows:
            self.path(row["id"]).unlink(missing_ok=True)
            with self.connect() as db:
                db.execute("UPDATE documents SET file_present = 0 WHERE id = ?", (row["id"],))
            self.log("file_expired", row["id"], row["filename"])
        known = {r.id for r in self.all()}
        for path in self.files.glob("*.pdf"):  # files whose record is gone
            if path.stem not in known and path.stat().st_mtime < dt.datetime.now().timestamp() - 3600:
                path.unlink(missing_ok=True)
        return len(rows)

    # ------------------------------------------------------------ activity
    def log(self, action: str, doc_id: str | None = None, filename: str | None = None, detail: str | None = None) -> None:
        with self.connect() as db:
            db.execute(
                "INSERT INTO events (at, document_id, filename, action, detail) VALUES (?, ?, ?, ?, ?)",
                (now(), doc_id, filename, action, detail),
            )

    def events(self, limit: int = 200, doc_id: str | None = None) -> list[dict]:
        where, args = ("WHERE document_id = ?", [doc_id]) if doc_id else ("", [])
        with self.connect() as db:
            rows = db.execute(f"SELECT * FROM events {where} ORDER BY seq DESC LIMIT ?", [*args, limit]).fetchall()
        return [dict(r) for r in rows]

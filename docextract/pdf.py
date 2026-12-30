"""Upload checks and PDF reading, through the isolated worker process."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import unicodedata
from pathlib import Path

from .config import Settings
from .models import ParsedDocument

WORKER = Path(__file__).with_name("pdf_worker.py")
MIN_CHARS_PER_PAGE = 25


class DocumentError(Exception):
    """A problem with the document that is safe to show to the user."""

    def __init__(self, code: str, message: str, unsupported: bool = False):
        super().__init__(message)
        self.code = code
        self.message = message
        self.unsupported = unsupported


_WORKER_ERRORS = {
    "corrupt": "This file is damaged or is not a real PDF.",
    "encrypted": "This PDF is password protected. Remove the password and upload it again.",
    "no_such_page": "That page does not exist.",
}


def safe_filename(name: str | None) -> str:
    """A display name only. Stored files use generated names."""
    name = unicodedata.normalize("NFC", name or "").replace("\\", "/").split("/")[-1]
    name = "".join(c for c in name if unicodedata.category(c)[0] != "C").strip()
    if not name:
        return "document.pdf"
    if len(name) > 120:
        stem, dot, suffix = name.rpartition(".")
        name = f"{stem[:110]}{dot}{suffix[:8]}" if dot else name[:120]
    return name


def check_upload(filename: str, head: bytes, size: int, settings: Settings) -> None:
    """Cheap checks that need no PDF parsing."""
    if not filename.lower().endswith(".pdf"):
        raise DocumentError("file_type", "Only PDF files are supported.")
    if size == 0:
        raise DocumentError("empty", "This file is empty.")
    if size > settings.max_file_bytes:
        raise DocumentError("file_size", f"This file is larger than {settings.max_file_mb} MB.")
    if not re.search(rb"%PDF-\d", head[:1024]):
        raise DocumentError("file_type", "This file is named .pdf but its content is not a PDF.")


def _run(settings: Settings, *args: str) -> bytes:
    # The worker never sees API keys or other settings.
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "TEMP", "TMP", "LANG") if k in os.environ}
    try:
        done = subprocess.run(
            [sys.executable, "-I", str(WORKER), *args],
            capture_output=True,
            timeout=settings.pdf_timeout_seconds,
            env=env,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise DocumentError("timeout", "This PDF took too long to read.") from None
    if done.returncode != 0:
        raise DocumentError("corrupt", _WORKER_ERRORS["corrupt"])
    if done.stdout.startswith(b'{"error"'):
        code = json.loads(done.stdout)["error"]
        raise DocumentError(code, _WORKER_ERRORS[code])
    return done.stdout


def inspect(path: Path, settings: Settings) -> int:
    """Open the PDF, check it is readable and within limits; return the page count."""
    pages = json.loads(_run(settings, "inspect", str(path)))["page_count"]
    if pages > settings.max_pages:
        raise DocumentError("page_count", f"This PDF has {pages} pages; the limit is {settings.max_pages}.")
    return pages


def parse(path: Path, settings: Settings) -> ParsedDocument:
    parsed = ParsedDocument.model_validate_json(_run(settings, "text", str(path)))
    chars = sum(p.chars for p in parsed.pages)
    if chars < MIN_CHARS_PER_PAGE:
        if any(p.has_images for p in parsed.pages):
            raise DocumentError(
                "scanned",
                "This looks like a scanned document: it has page images but no text. "
                "DocExtract reads digital PDFs only and does not run OCR.",
                unsupported=True,
            )
        raise DocumentError("no_text", "This PDF contains no readable text.", unsupported=True)
    if chars > settings.max_text_chars:
        raise DocumentError(
            "too_much_text", f"This PDF has more text than the {settings.max_text_chars:,} character limit."
        )
    return parsed


def render_page(path: Path, page: int, settings: Settings, dpi: int = 130) -> bytes:
    return _run(settings, "render", str(path), str(page), str(dpi))

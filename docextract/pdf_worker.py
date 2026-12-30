"""Runs in its own process: the only code that opens an untrusted PDF.

Usage: python pdf_worker.py inspect|text|render PATH [PAGE DPI]

A crash, hang or memory blow-up in the PDF library therefore cannot take the
web server down, and the process gets no API keys in its environment. MuPDF
does not run JavaScript, launch actions or embedded files here; pages are only
read as text or rasterised.
"""

from __future__ import annotations

import json
import sys


def _limit_resources() -> None:
    try:
        import resource
    except ImportError:  # Windows has no resource module; the timeout still applies
        return
    one_gb = 1024**3
    resource.setrlimit(resource.RLIMIT_AS, (2 * one_gb, 2 * one_gb))
    resource.setrlimit(resource.RLIMIT_CPU, (60, 60))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def _fail(code: str) -> None:
    sys.stdout.write(json.dumps({"error": code}))
    sys.exit(0)


def main(argv: list[str]) -> None:
    command, path = argv[0], argv[1]
    _limit_resources()
    import pymupdf

    pymupdf.TOOLS.mupdf_display_errors(False)
    pymupdf.TOOLS.mupdf_display_warnings(False)
    try:
        doc = pymupdf.open(path, filetype="pdf")
    except Exception:
        _fail("corrupt")
    if doc.needs_pass:
        _fail("encrypted")
    if not doc.is_pdf or doc.page_count < 1:
        _fail("corrupt")

    if command == "inspect":
        try:
            doc[0].get_text("text")
            doc[doc.page_count - 1].bound()
        except Exception:
            _fail("corrupt")
        sys.stdout.write(json.dumps({"page_count": doc.page_count, "repaired": bool(doc.is_repaired)}))
    elif command == "text":
        pages, words = [], []
        for number, page in enumerate(doc):
            # Use the page as a reader sees it, whatever its rotation.
            matrix = page.rotation_matrix
            chars = 0
            for w in page.get_text("words"):
                box = pymupdf.Rect(w[:4]) * matrix
                chars += len(w[4])
                words.append(
                    {"page": number, "x0": box.x0, "y0": box.y0, "x1": box.x1, "y1": box.y1, "text": w[4]}
                )
            pages.append(
                {
                    "number": number,
                    "width": page.rect.width,
                    "height": page.rect.height,
                    "chars": chars,
                    "has_images": bool(page.get_images()),
                }
            )
        keep = ("title", "author", "creator", "producer", "creationDate", "format")
        metadata = {k: str(v)[:200] for k, v in (doc.metadata or {}).items() if k in keep and v}
        sys.stdout.write(json.dumps({"pages": pages, "words": words, "metadata": metadata}))
    elif command == "render":
        number, dpi = int(argv[2]), int(argv[3])
        if not 0 <= number < doc.page_count:
            _fail("no_such_page")
        page = doc[number]
        # Cap the pixel count so a huge page cannot exhaust memory.
        longest = max(page.rect.width, page.rect.height, 1)
        dpi = max(1, min(dpi, int(2200 * 72 / longest)))
        sys.stdout.buffer.write(page.get_pixmap(dpi=dpi, alpha=False).tobytes("png"))


if __name__ == "__main__":
    main(sys.argv[1:])

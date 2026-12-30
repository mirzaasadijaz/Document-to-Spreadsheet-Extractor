"""Turns positioned words into rows and segments, and into plain text."""

from __future__ import annotations

from dataclasses import dataclass, field
from statistics import median

from .models import ParsedDocument, Word


@dataclass
class Segment:
    """Words on one row that are close enough to belong together."""

    words: list[Word]

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)

    @property
    def x0(self) -> float:
        return self.words[0].x0

    @property
    def x1(self) -> float:
        return self.words[-1].x1

    @property
    def y0(self) -> float:
        return min(w.y0 for w in self.words)

    @property
    def height(self) -> float:
        return max(w.y1 - w.y0 for w in self.words)


@dataclass
class Row:
    page: int
    words: list[Word] = field(default_factory=list)
    segments: list[Segment] = field(default_factory=list)

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)

    @property
    def y0(self) -> float:
        return min(w.y0 for w in self.words)

    @property
    def y1(self) -> float:
        return max(w.y1 for w in self.words)


def _segments(words: list[Word]) -> list[Segment]:
    groups = [[words[0]]]
    for word in words[1:]:
        previous = groups[-1][-1]
        height = max(previous.y1 - previous.y0, word.y1 - word.y0)
        # A normal space is about a quarter of the line height.
        if word.x0 - previous.x1 > height * 0.62:
            groups.append([word])
        else:
            groups[-1].append(word)
    return [Segment(g) for g in groups]


def build_rows(parsed: ParsedDocument) -> list[Row]:
    rows: list[Row] = []
    for page in parsed.pages:
        page_rows: list[list[Word]] = []
        words = [w for w in parsed.words if w.page == page.number]
        for word in sorted(words, key=lambda w: ((w.y0 + w.y1) / 2, w.x0)):
            middle = (word.y0 + word.y1) / 2
            target = None
            for candidate in reversed(page_rows[-3:]):
                centre = median((w.y0 + w.y1) / 2 for w in candidate)
                height = min(word.y1 - word.y0, candidate[0].y1 - candidate[0].y0)
                if abs(middle - centre) < height * 0.35:
                    target = candidate
                    break
            if target is None:
                page_rows.append([word])
            else:
                target.append(word)
        for group in page_rows:
            group.sort(key=lambda w: w.x0)
            rows.append(Row(page.number, group, _segments(group)))
    return rows


def to_text(parsed: ParsedDocument) -> str:
    """Plain text that keeps columns apart, for the language model."""
    lines: list[str] = []
    page = None
    for row in build_rows(parsed):
        if row.page != page:
            page = row.page
            lines.append(f"--- page {page + 1} ---")
        lines.append("   ".join(s.text for s in row.segments))
    return "\n".join(lines)

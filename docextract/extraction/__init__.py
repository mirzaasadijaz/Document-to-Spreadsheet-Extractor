"""Extraction engines. Each turns a parsed document into a ``RawInvoice``."""

from __future__ import annotations

from typing import Protocol

from ..config import Settings
from ..models import ParsedDocument, RawInvoice


class ExtractionError(Exception):
    """An engine failure with a message that is safe to show."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class Engine(Protocol):
    name: str  # shown to users and stored with each record
    simulated: bool  # True when no AI model is involved

    def extract(self, parsed: ParsedDocument) -> RawInvoice: ...


def build_engine(settings: Settings) -> Engine:
    if settings.mode == "live":
        from .llm import build_llm_engine

        return build_llm_engine(settings)
    from .rules import RuleEngine

    return RuleEngine()

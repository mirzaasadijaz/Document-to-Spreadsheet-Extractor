"""Settings, read from environment variables only."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class ConfigError(ValueError):
    """Raised at startup when an environment variable has an unusable value."""


def _int(env, name: str, default: int, low: int, high: int) -> int:
    raw = (env.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be a whole number") from None
    if not low <= value <= high:
        raise ConfigError(f"{name} must be between {low} and {high}")
    return value


@dataclass(frozen=True)
class Settings:
    mode: str = "demo"  # "demo" (rule-based, no AI) or "live" (LLM provider)
    provider: str = "anthropic"
    model: str = ""
    effort: str = ""
    api_key: str = field(default="", repr=False)
    base_url: str = ""
    llm_timeout_seconds: int = 90
    access_token: str = field(default="", repr=False)
    allowed_hosts: tuple[str, ...] = ("localhost", "127.0.0.1")
    secure_cookies: bool = False
    data_dir: Path = PROJECT_ROOT / "data"
    samples_dir: Path = PROJECT_ROOT / "samples"
    max_file_mb: int = 10
    max_pages: int = 20
    max_files_per_upload: int = 20
    max_documents: int = 500
    max_text_chars: int = 60_000
    pdf_timeout_seconds: int = 20
    retention_hours: int = 24
    workers: int = 2

    @property
    def max_file_bytes(self) -> int:
        return self.max_file_mb * 1024 * 1024

    @classmethod
    def from_env(cls, env=None) -> Settings:
        env = os.environ if env is None else env
        mode = (env.get("DOCEXTRACT_MODE") or "demo").strip().lower()
        if mode not in {"demo", "live"}:
            raise ConfigError("DOCEXTRACT_MODE must be 'demo' or 'live'")
        provider = (env.get("LLM_PROVIDER") or "anthropic").strip().lower()
        if provider not in {"anthropic", "openai"}:
            raise ConfigError("LLM_PROVIDER must be 'anthropic' or 'openai'")
        prefix = provider.upper()
        api_key = (env.get(f"{prefix}_API_KEY") or "").strip()
        model = (env.get("LLM_MODEL") or "").strip()
        if not model and provider == "anthropic":
            model = "claude-opus-5-6"
        if mode == "live":
            if not api_key:
                raise ConfigError(f"Live mode needs {prefix}_API_KEY")
            if not model:
                raise ConfigError("Live mode with OpenAI needs LLM_MODEL")
        effort = (env.get("LLM_EFFORT") or "").strip().lower()
        if effort not in {"", "low", "medium", "high"}:
            raise ConfigError("LLM_EFFORT must be low, medium or high")
        hosts = tuple(h.strip() for h in (env.get("DOCEXTRACT_ALLOWED_HOSTS") or "").split(",") if h.strip())
        token = (env.get("DOCEXTRACT_ACCESS_TOKEN") or "").strip()
        if token and len(token) < 16:
            raise ConfigError("DOCEXTRACT_ACCESS_TOKEN must be at least 16 characters")
        return cls(
            mode=mode,
            provider=provider,
            model=model,
            effort=effort,
            api_key=api_key,
            base_url=(env.get(f"{prefix}_BASE_URL") or "").strip() if mode == "live" else "",
            llm_timeout_seconds=_int(env, "LLM_TIMEOUT_SECONDS", 90, 5, 600),
            access_token=token,
            allowed_hosts=hosts or cls.allowed_hosts,
            secure_cookies=(env.get("DOCEXTRACT_SECURE_COOKIES") or "").strip().lower() in {"1", "true", "yes"},
            data_dir=Path(env.get("DOCEXTRACT_DATA_DIR") or cls.data_dir),
            samples_dir=Path(env.get("DOCEXTRACT_SAMPLES_DIR") or cls.samples_dir),
            max_file_mb=_int(env, "MAX_FILE_MB", 10, 1, 50),
            max_pages=_int(env, "MAX_PAGES", 20, 1, 200),
            max_files_per_upload=_int(env, "MAX_FILES_PER_UPLOAD", 20, 1, 100),
            max_documents=_int(env, "MAX_DOCUMENTS", 500, 1, 5000),
            max_text_chars=_int(env, "MAX_TEXT_CHARS", 60_000, 1_000, 400_000),
            pdf_timeout_seconds=_int(env, "PDF_TIMEOUT_SECONDS", 20, 2, 120),
            retention_hours=_int(env, "DOCUMENT_RETENTION_HOURS", 24, 1, 24 * 90),
            workers=_int(env, "WORKERS", 2, 1, 8),
        )

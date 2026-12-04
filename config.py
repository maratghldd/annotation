"""Настройки приложения.

Приложение работает только с локальной Ollama (http://127.0.0.1:11434).
Все параметры можно переопределить переменными окружения.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

APP_NAME = "Аннотатор документов"
APP_VERSION = "2.0.0"

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DATA_DIR = BASE_DIR / "data"
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"

_TRUE_VALUES = {"1", "true", "yes", "on", "да"}


def _env_str(name: str, default: str) -> str:
    value = os.environ.get(name)
    if value is None:
        return default
    value = value.strip()
    return value or default


def _env_bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in _TRUE_VALUES


def _env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    value = os.environ.get(name)
    if value is None:
        return default
    try:
        parsed = int(value.strip())
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, parsed))


@dataclass(frozen=True)
class Settings:
    """Неизменяемый набор настроек, собранный из окружения."""

    ollama_url: str
    connect_timeout: int
    read_timeout: int
    keep_alive: str

    enable_translation: bool
    enable_review: bool
    max_annotation_chars: int
    max_review_iterations: int
    chunk_chars: int
    max_chunks: int

    max_pdf_pages: int
    max_upload_mb: int
    task_ttl_hours: int

    host: str
    port: int
    log_level: str
    data_dir: Path

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def prompt_overrides_dir(self) -> Path:
        return self.data_dir / "prompts"

    @property
    def templates_dir(self) -> Path:
        return BASE_DIR / "templates"

    @property
    def static_dir(self) -> Path:
        return BASE_DIR / "static"

    @property
    def prompts_dir(self) -> Path:
        return BASE_DIR / "prompts"

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.uploads_dir.mkdir(parents=True, exist_ok=True)
        self.prompt_overrides_dir.mkdir(parents=True, exist_ok=True)


def load_settings() -> Settings:
    data_dir = Path(
        _env_str("DATA_DIR", str(DEFAULT_DATA_DIR))
    ).expanduser().resolve()

    return Settings(
        ollama_url=_env_str("OLLAMA_URL", DEFAULT_OLLAMA_URL).rstrip("/"),
        connect_timeout=_env_int("OLLAMA_CONNECT_TIMEOUT", 10, 1, 120),
        read_timeout=_env_int("OLLAMA_READ_TIMEOUT", 900, 30, 7200),
        keep_alive=_env_str("OLLAMA_KEEP_ALIVE", "15m"),
        enable_translation=_env_bool("ENABLE_TRANSLATION", True),
        enable_review=_env_bool("ENABLE_REVIEW", True),
        max_annotation_chars=_env_int("MAX_ANNOTATION_CHARS", 800, 200, 4000),
        max_review_iterations=_env_int("MAX_REVIEW_ITERATIONS", 2, 1, 5),
        chunk_chars=_env_int("CHUNK_CHARS", 6000, 1000, 20000),
        max_chunks=_env_int("MAX_CHUNKS", 12, 1, 200),
        max_pdf_pages=_env_int("MAX_PDF_PAGES", 50, 1, 500),
        max_upload_mb=_env_int("MAX_UPLOAD_MB", 50, 1, 500),
        task_ttl_hours=_env_int("TASK_TTL_HOURS", 6, 1, 168),
        host=_env_str("HOST", "127.0.0.1"),
        port=_env_int("PORT", 8000, 1, 65535),
        log_level=_env_str("LOG_LEVEL", "INFO").upper(),
        data_dir=data_dir,
    )


settings = load_settings()

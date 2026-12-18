"""Настройки приложения.

Приложение работает только с локальной Ollama (http://127.0.0.1:11434).
Все параметры можно переопределить переменными окружения.
"""
from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

APP_NAME = "Аннотирование документов"
APP_VERSION = "2.4.11"

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DATA_DIR = BASE_DIR / "data"
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"

logger = logging.getLogger(__name__)

_TRUE_VALUES = {"1", "true", "yes", "on", "да"}
_DURATION_RE = re.compile(r"^\d+(?:\.\d+)?(?:ns|us|µs|ms|s|m|h)$")


def normalize_keep_alive(value: Optional[str]) -> Optional[str]:
    """Приводит OLLAMA_KEEP_ALIVE к формату, который понимает Ollama.

    Ollama принимает длительность Go (``15m``, ``1h``) или число секунд.
    Устаревшее ``-1`` («держать вечно») больше не парсится и приводит к HTTP 400,
    поэтому такие значения отбрасываются — используется таймаут сервера.
    """
    raw = (value or "").strip().lower()
    if not raw:
        return None
    if raw in {"-1", "0", "0s", "off", "none"}:
        return None
    if raw.isdigit():
        return f"{raw}s"
    if _DURATION_RE.match(raw):
        return raw
    return None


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
    keep_alive: Optional[str]

    enable_translation: bool
    enable_review: bool
    max_annotation_chars: int
    max_review_iterations: int
    chunk_chars: int
    max_chunks: int
    annotation_direct_chars: int
    translate_workers: int
    fast_foreign_mode: bool

    max_pdf_pages: int
    ocr_lang: str
    ocr_dpi: int
    max_upload_mb: int
    task_ttl_hours: int

    chat_context_chars: int
    chat_history_messages: int
    chat_reply_tokens: int
    chat_deep_context_chars: int
    chat_deep_reply_tokens: int

    max_files_per_task: int
    max_active_tasks: int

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

    raw_keep_alive = _env_str("OLLAMA_KEEP_ALIVE", "15m")
    keep_alive = normalize_keep_alive(raw_keep_alive)
    if raw_keep_alive and keep_alive is None:
        logger.warning(
            "OLLAMA_KEEP_ALIVE=%r не поддерживается Ollama; используется значение по умолчанию.",
            raw_keep_alive,
        )

    return Settings(
        ollama_url=_env_str("OLLAMA_URL", DEFAULT_OLLAMA_URL).rstrip("/"),
        connect_timeout=_env_int("OLLAMA_CONNECT_TIMEOUT", 10, 1, 120),
        read_timeout=_env_int("OLLAMA_READ_TIMEOUT", 900, 30, 7200),
        keep_alive=keep_alive,
        enable_translation=_env_bool("ENABLE_TRANSLATION", True),
        enable_review=_env_bool("ENABLE_REVIEW", True),
        max_annotation_chars=_env_int("MAX_ANNOTATION_CHARS", 800, 200, 4000),
        max_review_iterations=_env_int("MAX_REVIEW_ITERATIONS", 1, 1, 5),
        chunk_chars=_env_int("CHUNK_CHARS", 6000, 1000, 20000),
        max_chunks=_env_int("MAX_CHUNKS", 12, 1, 200),
        annotation_direct_chars=_env_int("ANNOTATION_DIRECT_CHARS", 24000, 4000, 60000),
        translate_workers=_env_int("TRANSLATE_WORKERS", 2, 1, 4),
        fast_foreign_mode=_env_bool("FAST_FOREIGN_MODE", True),
        max_pdf_pages=_env_int("MAX_PDF_PAGES", 50, 1, 500),
        ocr_lang=_env_str("OCR_LANG", "rus+eng"),
        ocr_dpi=_env_int("OCR_DPI", 200, 100, 400),
        max_upload_mb=_env_int("MAX_UPLOAD_MB", 50, 1, 500),
        task_ttl_hours=_env_int("TASK_TTL_HOURS", 6, 1, 168),
        chat_context_chars=_env_int("CHAT_CONTEXT_CHARS", 12000, 2000, 30000),
        chat_history_messages=_env_int("CHAT_HISTORY_MESSAGES", 10, 0, 40),
        chat_reply_tokens=_env_int("CHAT_REPLY_TOKENS", 600, 100, 2000),
        chat_deep_context_chars=_env_int("CHAT_DEEP_CONTEXT_CHARS", 24000, 4000, 60000),
        chat_deep_reply_tokens=_env_int("CHAT_DEEP_REPLY_TOKENS", 1200, 200, 4000),
        max_files_per_task=_env_int("MAX_FILES_PER_TASK", 5000, 1, 50000),
        max_active_tasks=_env_int("MAX_ACTIVE_TASKS", 20, 1, 200),
        host=_env_str("HOST", "127.0.0.1"),
        port=_env_int("PORT", 8000, 1, 65535),
        log_level=_env_str("LOG_LEVEL", "INFO").upper(),
        data_dir=data_dir,
    )


settings = load_settings()

"""Разбор ответа модели-проверяющего.

Модель должна отвечать в формате:

    ===СТАТУС===
    PASS | FAIL
    ===ОТЧЁТ===
    ...
    ===ПЕРЕСКАЗ===
    ...
    ===КОНЕЦ===
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from .text import clean_annotation, normalize_text

STATUS_PASSED = "passed"
STATUS_FAILED = "failed"
STATUS_UNPARSED = "unparsed"

_MARK_STATUS = re.compile(r"===?\s*СТАТУС\s*===?", re.IGNORECASE)
_MARK_REPORT = re.compile(r"===?\s*ОТЧ[ЁЕ]Т\s*===?", re.IGNORECASE)
_MARK_ANNOTATION = re.compile(r"===?\s*ПЕРЕСКАЗ\s*===?", re.IGNORECASE)
_MARK_END = re.compile(r"===?\s*КОНЕЦ\s*===?", re.IGNORECASE)

_PASS_WORDS = re.compile(
    r"\bPASS\b|\bOK\b|ПРОЙДЕН|ПРОШ[ЕЁ]Л|КОРРЕКТ|ЗАМЕЧАНИ\w*\s+НЕТ|БЕЗ\s+ЗАМЕЧАНИЙ",
    re.IGNORECASE,
)
_FAIL_WORDS = re.compile(r"\bFAIL\b|НЕ\s+ПРОЙД|ОШИБ|ПРОБЛЕМ|ТРЕБУЕТ\s+ИСПРАВЛЕНИЯ", re.IGNORECASE)


@dataclass
class ReviewOutcome:
    annotation: str
    status: str
    report: str


def _section(text: str, start: re.Match, stop_markers) -> str:
    """Возвращает текст между маркером start и ближайшим из stop_markers."""
    begin = start.end()
    end = len(text)
    for marker in stop_markers:
        match = marker.search(text, begin)
        if match and match.start() < end:
            end = match.start()
    return text[begin:end].strip()


def _detect_status(raw: str) -> Optional[str]:
    value = raw.strip().strip("*_`#[] ").upper()
    if not value:
        return None
    # Сначала проверяем точное совпадение, чтобы «FAIL» не распознать как «PASS».
    if re.search(r"\bFAIL\b", value) or "НЕ ПРОЙД" in value:
        return STATUS_FAILED
    if re.search(r"\bPASS\b", value) or "ПРОЙД" in value or "OK" in value:
        return STATUS_PASSED
    if _FAIL_WORDS.search(value):
        return STATUS_FAILED
    if _PASS_WORDS.search(value):
        return STATUS_PASSED
    return None


def parse_review(response: str, fallback_annotation: str) -> ReviewOutcome:
    """Извлекает статус, отчёт и итоговую аннотацию из ответа модели."""
    text = normalize_text(response)
    fallback = clean_annotation(fallback_annotation)

    if not text:
        return ReviewOutcome(
            annotation=fallback,
            status=STATUS_UNPARSED,
            report="Модель проверки вернула пустой ответ.",
        )

    status_match = _MARK_STATUS.search(text)
    if not status_match:
        snippet = text[:400].strip()
        return ReviewOutcome(
            annotation=fallback,
            status=STATUS_UNPARSED,
            report="Не удалось разобрать ответ модели проверки. "
            f"Начало ответа: «{snippet}»",
        )

    status_raw = _section(text, status_match, (_MARK_REPORT, _MARK_ANNOTATION, _MARK_END))
    status = _detect_status(status_raw)

    report_match = _MARK_REPORT.search(text)
    annotation_match = _MARK_ANNOTATION.search(text)

    report = ""
    if report_match:
        report = _section(text, report_match, (_MARK_ANNOTATION, _MARK_END))
    if not report:
        report = "Отчёт не предоставлен."

    annotation = fallback
    if annotation_match:
        candidate = _section(text, annotation_match, (_MARK_END,))
        candidate = clean_annotation(candidate)
        # Принимаем ответ модели, только если это осмысленный текст,
        # а не заглушка вида «[пересказ без изменений]».
        if len(candidate) >= 15 and re.search(r"[A-Za-zА-Яа-яЁё]", candidate):
            annotation = candidate

    if status is None:
        return ReviewOutcome(
            annotation=annotation,
            status=STATUS_UNPARSED,
            report=f"Статус проверки не распознан: «{status_raw[:80]}». {report}".strip(),
        )

    return ReviewOutcome(annotation=annotation, status=status, report=report)

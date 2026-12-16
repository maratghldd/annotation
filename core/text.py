"""Работа с текстом: нормализация, обрезка, разбиение на фрагменты."""
from __future__ import annotations

import re
from typing import List, Tuple

_SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?…])\s+")
_MULTIPLE_BLANK_LINES = re.compile(r"\n{3,}")
_TRAILING_SPACES = re.compile(r"[ \t]+\n")
_SURROUNDING_QUOTES = re.compile(r'^[\s"«»„“”\'`]+|[\s"«»„“”\'`]+$')

_ANNOTATION_PREFIX = re.compile(
    r"^(?:"
    r"аннотация|краткий\s+пересказ|пересказ|краткое\s+содержание|"
    r"исправленная\s+аннотация|итоговая\s+аннотация|итог|ответ"
    r")\s*[:\-—–]\s*",
    re.IGNORECASE,
)

_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]")
_BRACKET_PLACEHOLDER_RE = re.compile(r"\[[^\[\]]{0,300}\]")
_TRAILING_ELLIPSIS_RE = re.compile(r"(?:\.{3,}|…)\s*$")

_QUOTE_PAIRS = {"«": "»", '"': '"', "“": "”", "„": "“", "'": "'", "`": "`"}


def _strip_wrapping_quotes(text: str) -> str:
    """Снимает парные кавычки, если они обёртывают весь текст."""
    changed = True
    while changed and len(text) >= 3:
        changed = False
        if _QUOTE_PAIRS.get(text[0]) == text[-1]:
            text = text[1:-1].strip()
            changed = True
    return text


def normalize_text(text: str) -> str:
    """Приводит переводы строк к \\n и убирает лишние пустые строки."""
    if not text:
        return ""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\u00a0", " ")
    text = _TRAILING_SPACES.sub("\n", text)
    lines = [line.strip() for line in text.split("\n")]
    text = "\n".join(lines)
    text = _MULTIPLE_BLANK_LINES.sub("\n\n", text)
    return text.strip()


def clamp_text(text: str, limit: int) -> str:
    """Обрезает текст до limit символов по границе предложения или слова."""
    text = normalize_text(text)
    if limit <= 0 or len(text) <= limit:
        return text

    cut = text[:limit]
    # Ищем ближайшую границу предложения в последней трети отреза.
    threshold = int(limit * 0.6)
    sentence_positions = [m.start() for m in re.finditer(r"[.!?…](?=\s|$)", cut)]
    for pos in reversed(sentence_positions):
        if pos >= threshold:
            return _fit_ellipsis(cut[: pos + 1], limit)

    space = cut.rfind(" ")
    if space >= threshold:
        return _fit_ellipsis(cut[:space], limit)
    return _fit_ellipsis(cut, limit)


def _fit_ellipsis(text: str, limit: int) -> str:
    """Добавляет многоточие, не выходя за limit символов."""
    text = text.rstrip(" ,;:-—")
    if len(text) + 2 <= limit:
        return text + " …"
    if len(text) + 1 <= limit:
        return text + "…"
    return text[: max(0, limit - 1)].rstrip(" ,;:-—") + "…"


def _split_long_unit(unit: str, chunk_chars: int) -> List[str]:
    """Делит слишком длинный абзац на куски по предложениям, затем по словам."""
    if len(unit) <= chunk_chars:
        return [unit]

    pieces: List[str] = []
    buffer = ""
    for sentence in _SENTENCE_BOUNDARY.split(unit):
        sentence = sentence.strip()
        if not sentence:
            continue
        candidate = f"{buffer} {sentence}".strip()
        if buffer and len(candidate) > chunk_chars:
            pieces.append(buffer)
            buffer = sentence
        else:
            buffer = candidate
        # Предложение само длиннее лимита — режем по словам.
        while len(buffer) > chunk_chars:
            cut = buffer.rfind(" ", 0, chunk_chars)
            if cut <= 0:
                cut = chunk_chars
            pieces.append(buffer[:cut].strip())
            buffer = buffer[cut:].strip()
    if buffer:
        pieces.append(buffer)
    return [p for p in pieces if p]


def split_chunks(text: str, chunk_chars: int, max_chunks: int = 0) -> Tuple[List[str], bool]:
    """Разбивает текст на фрагменты примерно по chunk_chars символов.

    Возвращает (фрагменты, обрезано_ли). Фрагменты собираются из целых
    абзацев, поэтому реальный размер может быть чуть меньше лимита.
    """
    text = normalize_text(text)
    if not text:
        return [], False
    if chunk_chars < 200:
        chunk_chars = 200

    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    units: List[str] = []
    for paragraph in paragraphs:
        units.extend(_split_long_unit(paragraph, chunk_chars))

    chunks: List[str] = []
    buffer: List[str] = []
    buffer_len = 0

    for unit in units:
        addition = len(unit) + (2 if buffer else 0)
        if buffer and buffer_len + addition > chunk_chars:
            chunks.append("\n\n".join(buffer))
            buffer, buffer_len = [], 0
        buffer.append(unit)
        buffer_len += addition

    if buffer:
        chunks.append("\n\n".join(buffer))

    truncated = False
    if max_chunks and len(chunks) > max_chunks:
        chunks = chunks[:max_chunks]
        truncated = True
    return chunks, truncated


def strip_cjk(text: str) -> str:
    """Обрезает ответ на первом иероглифе (модель иногда уходит в другой язык)."""
    match = _CJK_RE.search(text or "")
    if not match:
        return text
    return text[: match.start()].rstrip(" \n\t,.;:—–-")


def fit_annotation(text: str, limit: int) -> str:
    """Обрезает аннотацию по границе предложения и не добавляет многоточие."""
    text = normalize_text(text or "")
    if limit <= 0 or len(text) <= limit:
        return text

    cut = text[:limit]
    threshold = int(limit * 0.5)
    sentence_positions = [m.start() for m in re.finditer(r"[.!?…](?=\s|$)", cut)]
    for pos in reversed(sentence_positions):
        if pos >= threshold:
            return cut[: pos + 1].rstrip()
    space = cut.rfind(" ")
    if space >= threshold:
        return cut[:space].rstrip()
    return cut.rstrip(" ,;:-—")


def annotation_problem(text: str) -> str:
    """Возвращает причину, по которой текст не стоит сохранять как аннотацию."""
    value = (text or "").strip()
    if not value:
        return "пустая аннотация"
    if _BRACKET_PLACEHOLDER_RE.search(value):
        return "квадратные скобки-заглушки"
    if _TRAILING_ELLIPSIS_RE.search(value):
        return "многоточие в конце"
    return ""


def strip_trailing_ellipsis(text: str) -> str:
    return _TRAILING_ELLIPSIS_RE.sub("", text or "").rstrip()


def clean_annotation(text: str) -> str:
    """Убирает типичный «мусор» вокруг сгенерированной аннотации."""
    if not text:
        return ""

    text = strip_cjk(text)

    text = text.strip()
    # Снимаем markdown-ограждение, если модель его добавила.
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    text = text.strip()

    # Отрезаем служебные маркеры, если они просочились.
    text = re.split(r"===?\s*КОНЕЦ\s*===?", text, flags=re.IGNORECASE)[0]
    text = text.strip()

    # Снимаем подпись «Аннотация:», «Краткий пересказ:» и т.п. (до двух раз).
    for _ in range(2):
        new_text = _ANNOTATION_PREFIX.sub("", text, count=1).strip()
        if new_text == text:
            break
        text = new_text

    # Снимаем кавычки, если ими обёрнут весь текст.
    text = _strip_wrapping_quotes(text)
    if len(text) > 2:
        stripped = _SURROUNDING_QUOTES.sub("", text)
        if stripped and len(stripped) >= len(text) * 0.8:
            text = stripped.strip()

    # Модель иногда добавляет пояснение в квадратных скобках вместо ответа.
    text = _BRACKET_PLACEHOLDER_RE.sub("", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\s+([,.;:!?])", r"\1", text).strip()
    if not text:
        return ""

    return normalize_text(text)

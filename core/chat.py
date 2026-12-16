"""Контекст для чата по документу.

Полный текст в модель не отправляем: выбираем наиболее релевантные фрагменты
по словам вопроса. Это дешёвая замена retrieval без эмбеддингов.
"""
from __future__ import annotations

import re
from typing import List

from .text import clamp_text, normalize_text, split_chunks, strip_cjk

_WORD_RE = re.compile(r"[А-Яа-яЁёA-Za-z]{3,}")
_CHUNK_CHARS = 2000
_OVERVIEW_CHUNK_CHARS = 3000

_DEEP_MARKERS = re.compile(
    r"аннотац|пересказ|кратк\w*\s+(?:содерж|пересказ|обзор)|содержани|"
    r"о\s+ч[её]м|суть|главн|вывод|анализ|обзор|резюм|итог|тезис|смысл|"
    r"структур|обобщ|сжат|характеристик|не\s+просто\s+(?:набор\s+)?факт|"
    r"что\s+было|что\s+происход|опиши|расскажи\s+о",
    re.IGNORECASE,
)
_DETAIL_MARKERS = re.compile(
    r"сколько|какая|какой|какие|когда|где|кто|назови|перечисли|"
    r"цитат|номер|дата|сумм|процент|точн",
    re.IGNORECASE,
)
_SAVED_ANNOTATION_RE = re.compile(
    r"(текущ|сохранённ|сохраненн|готов).{0,24}аннотац", re.IGNORECASE
)
_FOLLOWUP_RE = re.compile(
    r"^(а|и|ещё|еще|подробнее|продолжи|дальше|тогда|почему|как)\b",
    re.IGNORECASE,
)


def detect_chat_mode(question: str) -> str:
    """Определяет режим ответа: ``deep`` для обзора, ``fast`` для деталей."""
    text = question or ""
    if _SAVED_ANNOTATION_RE.search(text):
        return "fast"
    if _DEEP_MARKERS.search(text):
        return "deep"
    if _DETAIL_MARKERS.search(text):
        return "fast"
    return "fast"


def is_followup_question(question: str) -> bool:
    """Короткий уточняющий вопрос, для которого важен предыдущий запрос."""
    return bool(_FOLLOWUP_RE.search((question or "").strip()))


def build_overview_context(document_text: str, budget_chars: int = 24000) -> str:
    """Берёт фрагменты, равномерно покрывающие весь документ.

    Нужен для вопросов «о чём документ», «сделай пересказ», «выдели главное»:
    в отличие от поиска по словам, здесь важнее охват, а не совпадения.
    """
    text = normalize_text(document_text)
    if not text:
        return ""

    budget = max(1000, int(budget_chars))
    if len(text) <= budget:
        return text

    chunks, _ = split_chunks(text, _OVERVIEW_CHUNK_CHARS, max_chunks=0)
    if len(chunks) <= 1:
        return clamp_text(text, budget)

    average = sum(len(chunk) for chunk in chunks) / len(chunks)
    slots = max(2, min(len(chunks), int(budget / (average + 40))))
    if slots >= len(chunks):
        indices = list(range(len(chunks)))
    else:
        indices = sorted(
            {
                round(position * (len(chunks) - 1) / (slots - 1))
                for position in range(slots)
            }
        )

    parts: dict = {}
    used = 0
    ordered = []
    if indices:
        ordered.append(indices[0])
        if indices[-1] != indices[0]:
            ordered.append(indices[-1])
        ordered.extend(indices[1:-1])

    for index in ordered:
        block = f"Фрагмент {index + 1} из {len(chunks)}:\n{chunks[index]}"
        if not parts:
            if len(block) > budget:
                return clamp_text(chunks[index], budget)
            parts[index] = block
            used += len(block) + 2
            continue

        remaining = budget - used
        if len(block) + 2 <= remaining:
            parts[index] = block
            used += len(block) + 2
            continue

        # Конец документа важен для обзора: при нехватке места берём хвост.
        if index == indices[-1] and remaining > 250:
            snippet = chunks[index][-(remaining - 80):].lstrip()
            parts[index] = (
                f"Фрагмент {index + 1} из {len(chunks)} (конец):\n{snippet}"
            )
            used = budget

    if not parts:
        return clamp_text(chunks[0], budget)

    note = (
        "Показаны фрагменты, равномерно распределённые по всему документу: "
        "начало, середина и конец."
    )
    body = "\n\n".join(parts[index] for index in sorted(parts))
    return f"{note}\n\n{body}"


def build_deep_context(
    document_text: str,
    digests: str = "",
    budget_chars: int = 24000,
) -> str:
    """Собирает контекст для обзора: сводку по всему документу и выборку."""
    digest_text = normalize_text(digests or "")
    if not digest_text:
        return build_overview_context(document_text, budget_chars)

    budget = max(1000, int(budget_chars))
    digest_budget = int(budget * 0.6)
    digest_part = clamp_text(digest_text, digest_budget)
    remainder = max(1000, budget - len(digest_part) - 160)
    raw_part = build_overview_context(document_text, remainder)
    header = "Сводка по всему документу (конспекты групп):\n"
    parts = [header + digest_part]
    if raw_part:
        parts.append("Дополнительные фрагменты документа:\n" + raw_part)
    return "\n\n".join(parts)


def build_chat_context(
    document_text: str,
    question: str,
    budget_chars: int = 12000,
) -> str:
    """Возвращает фрагменты документа, релевантные вопросу.

    Сначала берутся фрагменты с совпадениями по словам вопроса, затем —
    начало документа, пока не исчерпан бюджет символов.
    """
    text = normalize_text(document_text)
    if not text:
        return ""

    chunks, _ = split_chunks(text, _CHUNK_CHARS, max_chunks=0)
    if not chunks:
        return ""

    words = {word.lower() for word in _WORD_RE.findall(question)}
    scored = []
    for index, chunk in enumerate(chunks):
        lower = chunk.lower()
        score = sum(lower.count(word) for word in words)
        scored.append((score, index, chunk))

    selected: List[tuple] = []
    used = 0
    for score, index, chunk in sorted(scored, key=lambda item: (-item[0], item[1])):
        if score <= 0 and selected:
            break
        size = len(chunk) + 32
        if used + size > budget_chars:
            continue
        selected.append((index, chunk))
        used += size

    if not selected:
        for index, chunk in enumerate(chunks):
            size = len(chunk) + 32
            if used + size > budget_chars:
                break
            selected.append((index, chunk))
            used += size

    if not selected:
        return "Фрагмент 1:\n" + clamp_text(chunks[0], max(200, budget_chars))

    selected.sort(key=lambda item: item[0])
    return "\n\n".join(f"Фрагмент {index + 1}:\n{chunk}" for index, chunk in selected)


def format_chat_history(messages: List[dict], limit: int = 10) -> str:
    """Форматирует последние сообщения диалога для промпта."""
    if limit > 0:
        messages = messages[-limit:]
    lines = []
    for message in messages:
        content = (message.get("content") or "").strip()
        if not content:
            continue
        role = "Пользователь" if message.get("role") == "user" else "Ассистент"
        lines.append(f"{role}: {content}")
    return "\n\n".join(lines)


def clean_chat_reply(text: str) -> str:
    """Убирает служебные подписи вида «Ответ:» в начале ответа."""
    reply = strip_cjk((text or "").strip())
    reply = re.sub(r"^(ответ|ассистент)\s*:\s*", "", reply, flags=re.IGNORECASE)
    return reply.strip()

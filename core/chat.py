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

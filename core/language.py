"""Определение языка документа.

Нужно, чтобы не гонять русский текст через модель перевода:
это самый дорогой этап, а результат перевода всё равно совпадает с исходником.
Эвристика рассчитана на русский/украинский и латиницу; для остальных языков
возвращается ``other`` — такой текст переводим.
"""
from __future__ import annotations

import re
from typing import List

_CYRILLIC_RE = re.compile(r"[А-Яа-яЁёІіЇїЄєҐґ]")
_LATIN_RE = re.compile(r"[A-Za-z]")
_WORD_RE = re.compile(r"[А-Яа-яЁёІіЇїЄєҐґ]+")

# Буквы, которых нет в другом языке (или они там крайне редки).
_UKRAINIAN_CHARS = "іїєґІЇЄҐ"
_RUSSIAN_CHARS = "ыэъёЫЭЪЁ"

# Только различающиеся слова; общие («для», «при», «на», «не») не используем.
_UKRAINIAN_WORDS = {
    "що", "цей", "ця", "ці", "який", "яка", "які", "яке", "є", "щоб",
    "цього", "цьому", "або", "треба", "також", "можна", "потрібно",
    "відповідно", "зазначено", "документі", "документів", "використання",
}
_RUSSIAN_WORDS = {
    "что", "это", "этого", "чтобы", "является", "который", "которая",
    "которые", "также", "необходимо", "должен", "должна", "документ",
    "документа", "использования", "соответствии", "указано",
}


def detect_language(text: str, sample_limit: int = 50000) -> str:
    """Возвращает ``ru``, ``uk``, ``other`` или ``unknown``."""
    sample = (text or "")[:sample_limit]
    cyrillic_count = len(_CYRILLIC_RE.findall(sample))
    latin_count = len(_LATIN_RE.findall(sample))
    letters = cyrillic_count + latin_count
    if letters < 20:
        return "unknown"

    cyrillic_ratio = cyrillic_count / letters
    if cyrillic_ratio < 0.5:
        return "other"

    words: List[str] = _WORD_RE.findall(sample.lower())
    ukrainian_chars = sum(sample.count(char) for char in _UKRAINIAN_CHARS)
    russian_chars = sum(sample.count(char) for char in _RUSSIAN_CHARS)
    ukrainian_words = sum(1 for word in words if word in _UKRAINIAN_WORDS)
    russian_words = sum(1 for word in words if word in _RUSSIAN_WORDS)

    ukrainian_score = ukrainian_chars * 3 + ukrainian_words * 2
    russian_score = russian_chars * 3 + russian_words * 2

    # Достаточно пары украинских букв, если русских маркеров нет.
    if ukrainian_chars and ukrainian_score > russian_score:
        return "uk"
    if ukrainian_score > russian_score:
        return "uk"

    # Русский текст без «ы/э/ё» всё равно остаётся русским.
    if russian_score >= ukrainian_score and cyrillic_ratio > 0.7:
        return "ru"
    return "other"

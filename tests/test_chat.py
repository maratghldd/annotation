"""Тесты контекста чата."""
from core.chat import (
    build_chat_context,
    build_deep_context,
    build_overview_context,
    clean_chat_reply,
    detect_chat_mode,
    format_chat_history,
    is_followup_question,
)


def _text_with_marker(marker: str, filler: str = "обычный текст документа. ") -> str:
    return marker + " " + filler * 40


def test_context_selects_relevant_fragment():
    text = "\n\n".join(
        [
            _text_with_marker("Первый раздел про договор."),
            _text_with_marker("Второй раздел: Starlink и защита терминалов."),
            _text_with_marker("Третий раздел про оплату."),
        ]
    )
    context = build_chat_context(text, "Где упоминается Starlink?", budget_chars=8000)
    assert "Starlink" in context
    assert "Фрагмент 2" in context
    assert "Первый раздел" not in context


def test_context_falls_back_to_start_without_matches():
    text = "\n\n".join([_text_with_marker(f"Раздел {index}.") for index in range(4)])
    context = build_chat_context(text, "расскажи подробнее", budget_chars=5000)
    assert context.startswith("Фрагмент 1:")
    assert "Раздел 0" in context


def test_context_respects_budget():
    text = "\n\n".join([_text_with_marker(f"Раздел {index}.") for index in range(10)])
    context = build_chat_context(text, "Раздел", budget_chars=1200)
    assert len(context) <= 1400
    assert context


def test_context_handles_empty_document():
    assert build_chat_context("", "вопрос") == ""
    assert build_chat_context("   ", "вопрос") == ""


def test_history_formats_roles_and_limit():
    messages = [
        {"role": "user", "content": "Первый"},
        {"role": "assistant", "content": "Ответ"},
        {"role": "user", "content": "Второй"},
    ]
    text = format_chat_history(messages, limit=2)
    assert "Пользователь: Второй" in text
    assert "Ответ" in text
    assert "Первый" not in text


def test_clean_reply_removes_prefix():
    assert clean_chat_reply("Ответ: В документе сказано...") == "В документе сказано..."
    assert clean_chat_reply("  Ассистент:   текст  ") == "текст"


def test_detect_chat_mode_for_requests():
    assert detect_chat_mode("Сделай краткий пересказ документа") == "deep"
    assert detect_chat_mode("Покажи аннотацию, а не набор фактов") == "deep"
    assert detect_chat_mode("Покажи текущую аннотацию") == "fast"
    assert detect_chat_mode("Сколько человек в группировке?") == "fast"
    assert detect_chat_mode("Где сказано про Starlink?") == "fast"
    assert is_followup_question("а подробнее?") is True
    assert is_followup_question("Сколько человек?") is False


def test_overview_context_covers_document_edges():
    text = "\n\n".join(
        [
            _text_with_marker("НАЧАЛО документа."),
            _text_with_marker("Раздел 2."),
            _text_with_marker("Раздел 3."),
            _text_with_marker("Раздел 4."),
            _text_with_marker("Раздел 5."),
            _text_with_marker("КОНЕЦ документа."),
        ]
    )
    context = build_overview_context(text, budget_chars=4000)
    assert "равномерно распределённые" in context
    assert "НАЧАЛО" in context
    assert "КОНЕЦ" in context
    assert len(context) <= 5000


def test_overview_context_returns_short_document_whole():
    text = "Короткий документ целиком."
    assert build_overview_context(text, budget_chars=4000) == text


def test_deep_context_includes_document_summary():
    context = build_deep_context(
        "Текст документа.",
        "Группа 1: конспект всего документа.",
        budget_chars=2000,
    )
    assert "Сводка по всему документу" in context
    assert "Группа 1" in context

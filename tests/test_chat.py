"""Тесты контекста чата."""
from core.chat import build_chat_context, clean_chat_reply, format_chat_history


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

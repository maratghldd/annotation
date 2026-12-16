"""Тесты работы с текстом."""
from core.text import (
    annotation_problem,
    clamp_text,
    clean_annotation,
    fit_annotation,
    normalize_text,
    split_chunks,
)


def test_normalize_text_collapses_blank_lines():
    source = "  Первая строка  \r\n\r\n\r\n\r\nВторая  \r\n"
    assert normalize_text(source) == "Первая строка\n\nВторая"


def test_normalize_text_handles_empty():
    assert normalize_text("") == ""
    assert normalize_text(None) == ""


def test_clamp_text_keeps_limit_and_sentence_boundary():
    text = "Первое предложение. Второе предложение. Третье предложение."
    result = clamp_text(text, 40)
    assert len(result) <= 41
    assert result.endswith("…")
    assert "Первое" in result


def test_clamp_text_does_not_touch_short_text():
    assert clamp_text("Короткий текст", 100) == "Короткий текст"


def test_split_chunks_respects_size_and_preserves_content():
    paragraphs = ["Абзац номер %d. %s" % (index, "слово " * 30) for index in range(6)]
    text = "\n\n".join(paragraphs)
    chunks, truncated = split_chunks(text, 400, max_chunks=20)
    assert truncated is False
    assert len(chunks) > 1
    assert all(len(chunk) <= 400 for chunk in chunks)
    joined = "\n".join(chunks)
    for index in range(6):
        assert f"Абзац номер {index}" in joined


def test_split_chunks_truncates_by_max_chunks():
    text = "\n\n".join(f"Абзац {index}. " + "текст " * 60 for index in range(10))
    chunks, truncated = split_chunks(text, 300, max_chunks=3)
    assert truncated is True
    assert len(chunks) == 3


def test_split_chunks_handles_single_huge_paragraph():
    text = "Предложение без точки " * 500
    chunks, truncated = split_chunks(text, 500, max_chunks=0)
    assert truncated is False
    assert all(len(chunk) <= 500 for chunk in chunks)


def test_split_chunks_empty_text():
    assert split_chunks("   \n\n  ", 500) == ([], False)


def test_clean_annotation_removes_prefix_and_quotes():
    assert clean_annotation("Аннотация: «Текст документа»") == "Текст документа"
    assert clean_annotation("Краткий пересказ:\nТекст документа") == "Текст документа"
    assert clean_annotation("```\nТекст документа\n```") == "Текст документа"


def test_clean_annotation_removes_end_marker():
    raw = "Готовый текст аннотации.\n===КОНЕЦ==="
    assert clean_annotation(raw) == "Готовый текст аннотации."


def test_clean_annotation_rejects_placeholder():
    assert clean_annotation("[Финальный пересказ без изменений]") == ""


def test_clean_annotation_strips_cjk_drift():
    result = clean_annotation("Договор поставки оборудования. 这份文档是合同")
    assert "Договор поставки" in result
    assert "这份" not in result


def test_clean_annotation_removes_bracket_placeholders():
    result = clean_annotation("Договор поставки [вставить название] оборудования.")
    assert result == "Договор поставки оборудования."


def test_annotation_problem_detects_brackets_and_ellipsis():
    assert annotation_problem("[Аннотация]") == "квадратные скобки-заглушки"
    assert annotation_problem("Текст документа…") == "многоточие в конце"
    assert annotation_problem("Текст документа.") == ""


def test_fit_annotation_does_not_add_ellipsis():
    result = fit_annotation("Первое предложение. Второе предложение.", 20)
    assert len(result) <= 20
    assert not result.endswith("…")

"""Тесты разбора ответа модели-проверяющего."""
from core.review import (
    STATUS_FAILED,
    STATUS_PASSED,
    STATUS_UNPARSED,
    parse_review,
)

FALLBACK = "Исходная аннотация документа."


def build(status: str, report: str, annotation: str, end: bool = True) -> str:
    parts = [
        "===СТАТУС===",
        status,
        "===ОТЧЁТ===",
        report,
        "===ПЕРЕСКАЗ===",
        annotation,
    ]
    if end:
        parts.append("===КОНЕЦ===")
    return "\n".join(parts)


def test_parse_pass():
    outcome = parse_review(build("PASS", "Замечаний нет", "Аннотация после проверки."), FALLBACK)
    assert outcome.status == STATUS_PASSED
    assert outcome.report == "Замечаний нет"
    assert outcome.annotation == "Аннотация после проверки."


def test_parse_fail():
    outcome = parse_review(build("FAIL", "Вымышленный факт", "Исправленная аннотация."), FALLBACK)
    assert outcome.status == STATUS_FAILED
    assert outcome.report == "Вымышленный факт"
    assert outcome.annotation == "Исправленная аннотация."


def test_fail_is_not_parsed_as_pass():
    outcome = parse_review(build("FAIL", "Проблема", "Текст аннотации."), FALLBACK)
    assert outcome.status == STATUS_FAILED


def test_parse_russian_status_words():
    outcome = parse_review(build("ПРОЙДЕНА", "Ок", "Текст аннотации."), FALLBACK)
    assert outcome.status == STATUS_PASSED
    outcome = parse_review(build("НЕ ПРОЙДЕНА", "Ошибка", "Текст аннотации."), FALLBACK)
    assert outcome.status == STATUS_FAILED


def test_parse_without_end_marker():
    outcome = parse_review(build("PASS", "Ок", "Текст аннотации.", end=False), FALLBACK)
    assert outcome.status == STATUS_PASSED
    assert outcome.annotation == "Текст аннотации."


def test_parse_keeps_fallback_when_annotation_is_placeholder():
    outcome = parse_review(build("PASS", "Ок", "[пересказ без изменений]"), FALLBACK)
    assert outcome.status == STATUS_PASSED
    assert outcome.annotation == FALLBACK


def test_parse_without_markers():
    outcome = parse_review("Просто ответ модели без формата", FALLBACK)
    assert outcome.status == STATUS_UNPARSED
    assert outcome.annotation == FALLBACK
    assert "не удалось разобрать" in outcome.report.lower()


def test_parse_empty_response():
    outcome = parse_review("", FALLBACK)
    assert outcome.status == STATUS_UNPARSED
    assert outcome.annotation == FALLBACK


def test_parse_unknown_status():
    outcome = parse_review(build("МОЖЕТ БЫТЬ", "Ок", "Текст аннотации."), FALLBACK)
    assert outcome.status == STATUS_UNPARSED
    assert "статус" in outcome.report.lower()

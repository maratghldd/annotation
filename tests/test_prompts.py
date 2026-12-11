"""Тесты хранилища промптов."""
import pytest

from config import settings
from core.errors import PromptError
from core.prompts import PROMPT_NAMES, PromptStore


@pytest.fixture()
def store(tmp_path):
    overrides = tmp_path / "prompts"
    overrides.mkdir()
    return PromptStore(settings.prompts_dir, overrides)


def test_render_default_prompt(store):
    text = store.render("translate", filename="a.docx", part=1, parts=1, text="Привет")
    assert "Перевод:" in text
    assert "Привет" in text
    assert "a.docx" in text


def test_render_chat_prompt(store):
    text = store.render(
        "chat",
        annotation="Аннотация",
        context="Фрагмент документа",
        history="Пользователь: вопрос",
        question="Что в документе?",
        mode_instruction="РЕЖИМ: БЫСТРЫЙ ОТВЕТ.",
    )
    assert "Аннотация" in text
    assert "Фрагмент документа" in text
    assert "Что в документе?" in text


def test_save_and_reset_override(store):
    store.save("annotate", "Своя инструкция на {{ max_chars }} символов: {{ text }}")
    assert store.is_overridden("annotate")
    rendered = store.render("annotate", filename="x", max_chars=100, text="Материал")
    assert "Своя инструкция" in rendered
    assert "100" in rendered

    assert store.reset("annotate") is True
    assert not store.is_overridden("annotate")
    assert store.reset("annotate") is False
    assert "Своя инструкция" not in store.render("annotate", filename="x", max_chars=1, text="t")


def test_unknown_variable_rejected(store):
    with pytest.raises(PromptError):
        store.save("translate", "Перевод: {{ missing_variable }}")


def test_empty_prompt_rejected(store):
    with pytest.raises(PromptError):
        store.save("translate", "   ")


def test_invalid_template_rejected(store):
    with pytest.raises(PromptError):
        store.save("translate", "{% if %}")


def test_unknown_prompt_name_rejected(store):
    with pytest.raises(PromptError):
        store.raw("nope")


def test_describe_contains_all_prompts(store):
    described = store.describe()
    assert set(described) == set(PROMPT_NAMES)
    for name in PROMPT_NAMES:
        assert described[name]["content"]
        assert described[name]["title"]
        assert described[name]["variables"]


def test_describe_contains_variable_hints(store):
    described = store.describe()
    details = described["translate"]["variable_details"]
    names = [item["name"] for item in details]
    assert names == ["filename", "part", "parts", "text"]
    assert all(item["description"] for item in details)


def test_syntax_error_is_explained(store):
    with pytest.raises(PromptError) as error:
        store.save("translate", "Перевод: {{ text } цук")
    message = str(error.value)
    assert "строке" in message
    assert "{{ имя }}" in message
    assert "expected token" not in message


def test_unknown_variable_error_lists_allowed(store):
    with pytest.raises(PromptError) as error:
        store.save("translate", "Перевод: {{ missing }}")
    message = str(error.value)
    assert "Неизвестные переменные" in message
    assert "{{ text }}" in message

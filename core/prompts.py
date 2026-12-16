"""Промпты: встроенные шаблоны и пользовательские переопределения.

Встроенные шаблоны лежат в prompts/*.txt. Изменения из интерфейса
сохраняются в data/prompts/*.txt и имеют приоритет. Сброс удаляет
переопределение, возвращая встроенный шаблон.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, Tuple

from jinja2 import StrictUndefined, Template, TemplateError, TemplateSyntaxError, UndefinedError

from .errors import PromptError

PROMPT_NAMES: Tuple[str, ...] = ("translate", "digest", "annotate", "review", "fix", "chat")

PROMPT_TITLES: Dict[str, str] = {
    "translate": "Перевод",
    "digest": "Конспект фрагмента",
    "annotate": "Аннотация",
    "review": "Проверка",
    "fix": "Исправление",
    "chat": "Чат по документу",
}

# Переменные, которые pipeline передаёт в каждый шаблон.
PROMPT_VARIABLES: Dict[str, Tuple[str, ...]] = {
    "translate": ("filename", "part", "parts", "text"),
    "digest": ("part", "parts", "max_chars", "text"),
    "annotate": ("filename", "max_chars", "text", "repair_note"),
    "review": ("original_text", "annotation"),
    "fix": ("original_text", "annotation", "issues", "max_chars"),
    "chat": ("annotation", "context", "history", "question", "mode_instruction"),
}

# Пояснения для интерфейса: что означает каждая переменная.
PROMPT_VARIABLE_HINTS: Dict[str, str] = {
    "filename": "имя файла, помогает модели понять, что за документ перед ней",
    "text": "текст фрагмента документа, который обрабатывается",
    "part": "номер текущего фрагмента",
    "parts": "общее количество фрагментов",
    "max_chars": "предельная длина результата в символах",
    "repair_note": "комментарий для повторной генерации аннотации",
    "original_text": "исходный текст или конспекты фрагментов, с которыми сверяется аннотация",
    "annotation": "аннотация документа",
    "issues": "замечания проверки, которые нужно устранить",
    "context": "наиболее релевантные фрагменты документа",
    "history": "предыдущие сообщения диалога",
    "question": "вопрос пользователя",
    "mode_instruction": "подсказка для выбранного режима: быстрый или глубокий ответ",
}

_SIMPLE_VARIABLE_RE = re.compile(r"{{\s*([A-Za-z_][A-Za-z0-9_]*)\s*}}")

_MAX_PROMPT_LENGTH = 20000


class PromptStore:
    def __init__(self, defaults_dir: Path, overrides_dir: Path) -> None:
        self.defaults_dir = Path(defaults_dir)
        self.overrides_dir = Path(overrides_dir)

    # ------------------------------------------------------------- служебное

    @staticmethod
    def _validate_name(name: str) -> str:
        if name not in PROMPT_NAMES:
            raise PromptError(f"Неизвестный промпт: {name}")
        return name

    def _override_path(self, name: str) -> Path:
        return self.overrides_dir / f"{name}.txt"

    def _default_path(self, name: str) -> Path:
        return self.defaults_dir / f"{name}.txt"

    # ------------------------------------------------------------- чтение

    def raw(self, name: str) -> str:
        """Текст промпта: переопределение, иначе встроенный шаблон."""
        name = self._validate_name(name)
        override = self._override_path(name)
        path = override if override.exists() else self._default_path(name)
        try:
            return path.read_text(encoding="utf-8")
        except OSError as error:
            raise PromptError(f"Не удалось прочитать промпт «{name}»: {error}") from error

    def default_raw(self, name: str) -> str:
        name = self._validate_name(name)
        try:
            return self._default_path(name).read_text(encoding="utf-8")
        except OSError as error:
            raise PromptError(
                f"Встроенный промпт «{name}» не найден: {error}"
            ) from error

    def is_overridden(self, name: str) -> bool:
        return self._override_path(self._validate_name(name)).exists()

    # ------------------------------------------------------------- рендер

    def render(self, name: str, **context) -> str:
        name = self._validate_name(name)
        try:
            template = Template(self.raw(name), undefined=StrictUndefined)
            return template.render(**context)
        except UndefinedError as error:
            raise PromptError(
                f"В промпте «{name}» используется неизвестная переменная: {error}"
            ) from error
        except TemplateError as error:
            raise PromptError(f"Ошибка шаблона промпта «{name}»: {error}") from error

    # ------------------------------------------------------------- запись

    def save(self, name: str, content: str) -> None:
        name = self._validate_name(name)
        content = (content or "").strip()
        if not content:
            raise PromptError("Промпт не может быть пустым.")
        if len(content) > _MAX_PROMPT_LENGTH:
            raise PromptError(f"Промпт длиннее {_MAX_PROMPT_LENGTH} символов.")

        allowed = PROMPT_VARIABLES[name]
        used = set(_SIMPLE_VARIABLE_RE.findall(content))
        unknown = sorted(used - set(allowed))
        if unknown:
            raise PromptError(
                "Неизвестные переменные: "
                + ", ".join(f"{{{{ {variable} }}}}" for variable in unknown)
                + ". Доступны: "
                + ", ".join(f"{{{{ {variable} }}}}" for variable in allowed)
                + "."
            )

        try:
            template = Template(content, undefined=StrictUndefined)
        except TemplateSyntaxError as error:
            raise PromptError(
                self._syntax_error_message(error, content)
            ) from error
        except TemplateError as error:
            raise PromptError(
                "Шаблон не сохранён: проверьте синтаксис и парность фигурных скобок. "
                "Переменные записываются как {{ имя }}."
            ) from error

        dummy = {variable: "x" for variable in allowed}
        try:
            template.render(**dummy)
        except UndefinedError as error:
            raise PromptError(
                "В шаблоне используется переменная, которой нет в pipeline. "
                "Доступны: "
                + ", ".join(f"{{{{ {variable} }}}}" for variable in allowed)
                + "."
            ) from error

        self.overrides_dir.mkdir(parents=True, exist_ok=True)
        try:
            self._override_path(name).write_text(content + "\n", encoding="utf-8")
        except OSError as error:
            raise PromptError(f"Не удалось сохранить промпт: {error}") from error

    @staticmethod
    def _syntax_error_message(error: TemplateSyntaxError, content: str) -> str:
        line_number = error.lineno or 0
        line_text = ""
        lines = content.splitlines()
        if 1 <= line_number <= len(lines):
            line_text = lines[line_number - 1].strip()[:160]
        message = f"Шаблон не сохранён: ошибка синтаксиса в строке {line_number}."
        if line_text:
            message += f" Строка: «{line_text}»."
        message += (
            " Переменные записываются как {{ имя }}; проверьте, что открывающие "
            "и закрывающие скобки парные."
        )
        return message

    def reset(self, name: str) -> bool:
        """Удаляет переопределение. Возвращает True, если оно было."""
        name = self._validate_name(name)
        path = self._override_path(name)
        if path.exists():
            path.unlink()
            return True
        return False

    def describe(self) -> Dict[str, dict]:
        """Состояние всех промптов для интерфейса."""
        result: Dict[str, dict] = {}
        for name in PROMPT_NAMES:
            result[name] = {
                "title": PROMPT_TITLES[name],
                "content": self.raw(name),
                "default": self.default_raw(name),
                "overridden": self.is_overridden(name),
                "variables": list(PROMPT_VARIABLES[name]),
                "variable_details": [
                    {
                        "name": variable,
                        "description": PROMPT_VARIABLE_HINTS.get(variable, ""),
                    }
                    for variable in PROMPT_VARIABLES[name]
                ],
            }
        return result

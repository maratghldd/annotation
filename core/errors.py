"""Исключения приложения."""
from __future__ import annotations


class AppError(Exception):
    """Базовая ошибка с сообщением, пригодным для показа пользователю."""


class OllamaError(AppError):
    """Ollama вернула ошибку или ответила неожиданным образом."""


class OllamaUnavailable(OllamaError):
    """Нет соединения с Ollama."""


class PipelineError(AppError):
    """Не удалось обработать документ."""


class PromptError(AppError):
    """Проблема с шаблоном промпта."""


class Cancelled(Exception):
    """Задача отменена пользователем."""

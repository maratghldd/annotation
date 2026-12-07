"""Клиент локальной Ollama.

Используется только HTTP API на localhost. Никаких внешних сервисов.
Генерация идёт потоком, поэтому отмену задачи можно обработать
между токенами, не дожидаясь конца ответа.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Callable, List, Optional, Sequence, Set, Tuple

import requests

from .errors import Cancelled, OllamaError, OllamaUnavailable

logger = logging.getLogger(__name__)

CancelCheck = Optional[Callable[[], bool]]


@dataclass(frozen=True)
class OllamaModel:
    name: str
    size: int = 0
    modified_at: str = ""
    loaded: bool = False

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "size": self.size,
            "modified_at": self.modified_at,
            "loaded": self.loaded,
        }


@dataclass(frozen=True)
class ModelSet:
    """Модели для трёх этапов обработки."""

    translate: str
    annotate: str
    review: str

    def __post_init__(self) -> None:
        for field_name in ("translate", "annotate", "review"):
            value = getattr(self, field_name)
            if not value or not value.strip():
                raise ValueError(f"Не выбрана модель для этапа «{field_name}»")

    def unique(self) -> Tuple[str, ...]:
        """Уникальные имена моделей в стабильном порядке."""
        seen: Set[str] = set()
        result: List[str] = []
        for name in (self.translate, self.annotate, self.review):
            if name not in seen:
                seen.add(name)
                result.append(name)
        return tuple(result)


class OllamaClient:
    def __init__(
        self,
        base_url: str,
        connect_timeout: int = 10,
        read_timeout: int = 900,
        keep_alive: Optional[str] = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = (connect_timeout, read_timeout)
        self.keep_alive = keep_alive

    # ------------------------------------------------------------------ HTTP

    def _url(self, path: str) -> str:
        return f"{self.base_url}{path}"

    @staticmethod
    def _describe_request_error(error: Exception) -> str:
        if isinstance(error, requests.exceptions.ConnectTimeout):
            return "истекло время ожидания подключения"
        if isinstance(error, requests.exceptions.ReadTimeout):
            return "модель не ответила за отведённое время"
        if isinstance(error, requests.exceptions.ConnectionError):
            return "нет соединения (запущена ли Ollama?)"
        return str(error)

    def _request(self, method: str, path: str, **kwargs):
        try:
            return requests.request(
                method, self._url(path), timeout=self.timeout, **kwargs
            )
        except requests.exceptions.RequestException as error:
            message = self._describe_request_error(error)
            raise OllamaUnavailable(
                f"Ollama недоступна по адресу {self.base_url}: {message}"
            ) from error

    def is_available(self) -> bool:
        try:
            response = self._request("GET", "/api/tags")
        except OllamaUnavailable:
            return False
        return response.status_code == 200

    def list_models(self) -> List[OllamaModel]:
        response = self._request("GET", "/api/tags")
        if response.status_code != 200:
            raise OllamaError(
                f"Ollama вернула HTTP {response.status_code} при запросе списка моделей."
            )
        try:
            data = response.json()
        except ValueError as error:
            raise OllamaError("Ollama вернула некорректный JSON со списком моделей.") from error

        loaded = set(self.running_model_names())
        models: List[OllamaModel] = []
        for item in data.get("models", []):
            name = item.get("name") or item.get("model") or ""
            if not name:
                continue
            models.append(
                OllamaModel(
                    name=name,
                    size=int(item.get("size") or 0),
                    modified_at=str(item.get("modified_at") or ""),
                    loaded=name in loaded,
                )
            )
        models.sort(key=lambda model: model.name.lower())
        return models

    def running_model_names(self) -> List[str]:
        try:
            response = self._request("GET", "/api/ps")
        except OllamaUnavailable:
            return []
        if response.status_code != 200:
            return []
        try:
            data = response.json()
        except ValueError:
            return []
        return [
            str(item.get("name") or item.get("model") or "")
            for item in data.get("models", [])
            if item.get("name") or item.get("model")
        ]

    # -------------------------------------------------------------- Генерация

    def generate(
        self,
        model: str,
        prompt: str,
        cancel: CancelCheck = None,
        temperature: float = 0.2,
        num_predict: Optional[int] = None,
    ) -> str:
        """Отправляет промпт модели и возвращает текст ответа.

        Ответ читается потоком: так работает отмена и не рвётся соединение
        на длинных ответах.
        """
        if not model:
            raise OllamaError("Не указана модель Ollama.")

        options = {"temperature": temperature}
        if num_predict:
            options["num_predict"] = int(num_predict)

        payload = {
            "model": model,
            "prompt": prompt,
            "stream": True,
            "think": False,
            "options": options,
        }
        if self.keep_alive:
            payload["keep_alive"] = self.keep_alive

        try:
            return self._generate_stream(payload, model, cancel)
        except OllamaError as error:
            # Разные версии Ollama по-разному разбирают keep_alive.
            # Если проблема только в нём — повторяем без параметра.
            if "keep_alive" in payload and self._is_keep_alive_error(error):
                logger.warning(
                    "Ollama отклонила keep_alive=%r (%s). Повторяю без параметра.",
                    payload["keep_alive"],
                    error,
                )
                payload.pop("keep_alive", None)
                return self._generate_stream(payload, model, cancel)
            raise

    @staticmethod
    def _is_keep_alive_error(error: Exception) -> bool:
        text = str(error).lower()
        return "duration" in text or "keep_alive" in text or "keep alive" in text

    def _generate_stream(
        self, payload: dict, model: str, cancel: CancelCheck
    ) -> str:
        try:
            response = requests.post(
                self._url("/api/generate"),
                json=payload,
                timeout=self.timeout,
                stream=True,
            )
        except requests.exceptions.RequestException as error:
            message = self._describe_request_error(error)
            raise OllamaUnavailable(
                f"Не удалось обратиться к модели «{model}»: {message}"
            ) from error

        parts: List[str] = []
        try:
            if response.status_code != 200:
                raise OllamaError(self._error_message(response, model))

            for raw_line in response.iter_lines(decode_unicode=True):
                if cancel is not None and cancel():
                    raise Cancelled()
                if not raw_line:
                    continue
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                except ValueError:
                    continue
                if isinstance(data, dict) and data.get("error"):
                    raise OllamaError(f"Ошибка модели «{model}»: {data['error']}")
                if isinstance(data, dict):
                    chunk = data.get("response")
                    if chunk:
                        parts.append(chunk)
                    if data.get("done"):
                        break
        finally:
            response.close()

        result = "".join(parts).strip()
        if cancel is not None and cancel():
            raise Cancelled()
        return result

    @staticmethod
    def _error_message(response, model: str) -> str:
        detail = ""
        try:
            payload = response.json()
            detail = str(payload.get("error") or "").strip()
        except ValueError:
            detail = response.text.strip()[:300]
        if not detail:
            detail = "пустой ответ"
        if response.status_code == 404:
            return f"Модель «{model}» не найдена в Ollama. Скачайте её: ollama pull {model}"
        return f"Ollama вернула HTTP {response.status_code} для модели «{model}»: {detail}"

    def warm_up(self, model: str) -> None:
        """Просит Ollama загрузить модель в память заранее."""
        payload = {"model": model, "prompt": "", "stream": False}
        if self.keep_alive:
            payload["keep_alive"] = self.keep_alive

        response = self._request("POST", "/api/generate", json=payload)
        if response.status_code == 200:
            return

        error = self._error_message(response, model)
        if "keep_alive" in payload and self._is_keep_alive_error(OllamaError(error)):
            logger.warning(
                "Ollama отклонила keep_alive=%r при прогреве. Повторяю без параметра.",
                payload["keep_alive"],
            )
            payload.pop("keep_alive", None)
            response = self._request("POST", "/api/generate", json=payload)
            if response.status_code == 200:
                return
            error = self._error_message(response, model)
        raise OllamaError(error)

    def tags_for_diagnostics(self) -> Sequence[str]:
        """Имена всех доступных моделей (для сообщений об ошибках)."""
        return tuple(model.name for model in self.list_models())

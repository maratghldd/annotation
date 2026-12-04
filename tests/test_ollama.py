"""Тесты клиента Ollama без сети."""
import pytest

from core.errors import OllamaError
from core.ollama import OllamaClient


def test_generate_retries_without_keep_alive(monkeypatch):
    client = OllamaClient("http://127.0.0.1:9", keep_alive="-1")
    payloads = []

    def fake_stream(payload, model, cancel):
        payloads.append(dict(payload))
        if "keep_alive" in payload:
            raise OllamaError(
                'Ollama вернула HTTP 400 для модели «m»: '
                'time: missing unit in duration "-1"'
            )
        return "готово"

    monkeypatch.setattr(client, "_generate_stream", fake_stream)

    assert client.generate("m", "prompt") == "готово"
    assert "keep_alive" in payloads[0]
    assert "keep_alive" not in payloads[1]


def test_generate_does_not_retry_other_errors(monkeypatch):
    client = OllamaClient("http://127.0.0.1:9", keep_alive="15m")
    calls = []

    def fake_stream(payload, model, cancel):
        calls.append(dict(payload))
        raise OllamaError("Модель «m» не найдена в Ollama")

    monkeypatch.setattr(client, "_generate_stream", fake_stream)

    with pytest.raises(OllamaError):
        client.generate("m", "prompt")
    assert len(calls) == 1


def test_generate_without_keep_alive_has_no_field(monkeypatch):
    client = OllamaClient("http://127.0.0.1:9", keep_alive=None)
    captured = {}

    def fake_stream(payload, model, cancel):
        captured.update(payload)
        return "ok"

    monkeypatch.setattr(client, "_generate_stream", fake_stream)
    assert client.generate("m", "p") == "ok"
    assert "keep_alive" not in captured

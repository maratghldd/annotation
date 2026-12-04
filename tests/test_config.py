"""Тесты нормализации настроек Ollama."""
from config import normalize_keep_alive


def test_keep_alive_accepts_duration():
    assert normalize_keep_alive("15m") == "15m"
    assert normalize_keep_alive("1h") == "1h"
    assert normalize_keep_alive("90s") == "90s"


def test_keep_alive_accepts_seconds():
    assert normalize_keep_alive("300") == "300s"


def test_keep_alive_rejects_legacy_minus_one():
    # Ollama больше не парсит "-1" как длительность и отвечает HTTP 400.
    assert normalize_keep_alive("-1") is None
    assert normalize_keep_alive("0") is None
    assert normalize_keep_alive("off") is None


def test_keep_alive_rejects_garbage():
    assert normalize_keep_alive("abc") is None
    assert normalize_keep_alive("15 minutes") is None
    assert normalize_keep_alive("") is None
    assert normalize_keep_alive(None) is None

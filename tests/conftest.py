"""Общая настройка тестов: изоляция данных и Ollama."""
import os
import sys
import tempfile
from pathlib import Path

import pytest

_TEMP_DATA = tempfile.mkdtemp(prefix="annotator-tests-")
os.environ["DATA_DIR"] = _TEMP_DATA
os.environ["OLLAMA_URL"] = "http://127.0.0.1:9"
os.environ["OLLAMA_CONNECT_TIMEOUT"] = "1"
os.environ["OLLAMA_READ_TIMEOUT"] = "5"

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DATA_DIR = Path(_TEMP_DATA)


@pytest.fixture(autouse=True)
def _clear_llm_cache():
    from core.pipeline import clear_llm_cache

    clear_llm_cache()
    yield
    clear_llm_cache()

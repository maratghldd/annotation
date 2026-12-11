"""Интеграционные тесты HTTP API с фейковой Ollama."""
import io
import time

import pytest
from docx import Document
from fastapi.testclient import TestClient

import app as app_module
import core.jobs as jobs_module
from core.ollama import OllamaModel

MODELS = ("m-translate", "m-annotate", "m-review")
TERMINAL = ("completed", "failed", "cancelled")


class FakeOllama:
    """Заменитель клиента Ollama: детерминированные ответы без сети."""

    def __init__(self, *args, **kwargs):
        pass

    def list_models(self):
        return [OllamaModel(name) for name in MODELS]

    def is_available(self):
        return True

    def warm_up(self, model):
        return None

    def generate(self, model, prompt, cancel=None, temperature=0.2, num_predict=None):
        if "Переведи фрагмент документа" in prompt:
            return "Переведённый текст."
        if "Составь конспект фрагмента" in prompt:
            return "Ключевой факт."
        if "Составь аннотацию документа" in prompt:
            return "Аннотация тестового документа о поставке оборудования."
        if "===СТАТУС===" in prompt:
            return (
                "===СТАТУС===\nPASS\n"
                "===ОТЧЁТ===\nЗамечаний нет\n"
                "===ПЕРЕСКАЗ===\nАннотация тестового документа о поставке оборудования.\n"
                "===КОНЕЦ==="
            )
        if "Вопрос:" in prompt and "Фрагменты документа:" in prompt:
            return "В документе сказано: поставка оборудования по договору."
        if "Исправь аннотацию" in prompt:
            return "Исправленная аннотация тестового документа."
        raise AssertionError("Неизвестный промпт: " + prompt[:120])


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(app_module, "_client", lambda *args, **kwargs: FakeOllama())
    monkeypatch.setattr(jobs_module, "OllamaClient", FakeOllama)
    with TestClient(app_module.app) as test_client:
        yield test_client


def make_docx_bytes(text="Договор поставки оборудования."):
    document = Document()
    document.add_paragraph(text)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def write_docx(path, text="Договор поставки оборудования."):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(make_docx_bytes(text))
    return path


def wait_terminal(client, task_id, timeout=15.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        response = client.get(f"/api/tasks/{task_id}")
        assert response.status_code == 200
        snapshot = response.json()
        if snapshot["status"] in TERMINAL:
            return snapshot
        time.sleep(0.05)
    raise AssertionError("Задача не завершилась за отведённое время")


def base_payload(source, output):
    return {
        "source_folder": str(source),
        "output_folder": str(output),
        "translate_model": MODELS[0],
        "annotate_model": MODELS[1],
        "review_model": MODELS[2],
        "enable_translation": False,
        "enable_review": False,
        "max_annotation_chars": 400,
    }


def test_config_and_health(client):
    response = client.get("/api/config")
    assert response.status_code == 200
    config = response.json()
    assert config["defaults"]["max_annotation_chars"] > 0
    assert ".docx" in config["supported_extensions"]
    assert config["limits"]["max_annotation_chars"] == [200, 4000]

    health = client.get("/api/health").json()
    assert health["ok"] is True
    assert health["ollama"] is True


def test_index_page_renders(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "Аннотирование документов" in response.text
    assert "/static/app.js" in response.text


def test_models_endpoint(client):
    response = client.get("/api/models")
    assert response.status_code == 200
    payload = response.json()
    assert [model["name"] for model in payload["models"]] == list(MODELS)


def test_folder_analysis_end_to_end(client, tmp_path):
    source = tmp_path / "src"
    write_docx(source / "2024" / "dogovor.docx")
    output = tmp_path / "out"

    response = client.post("/api/tasks/folder", json=base_payload(source, output))
    assert response.status_code == 202, response.text
    task_id = response.json()["id"]

    snapshot = wait_terminal(client, task_id)
    assert snapshot["status"] == "completed", snapshot
    assert snapshot["total_files"] == 1
    assert snapshot["processed_files"] == 1
    assert snapshot["success_count"] == 1

    results = client.get(f"/api/results/{task_id}").json()["results"]
    assert len(results) == 1
    result = results[0]
    assert result["status"] == "success"
    assert result["title"].startswith("Аннотация тестового")
    assert result["relative_path"].endswith("dogovor.docx")
    assert (output / "2024" / "dogovor.docx").exists()

    download = client.get(f"/api/files/{task_id}/{result['id']}")
    assert download.status_code == 200
    assert download.content[:2] == b"PK"

    patched = client.patch(
        f"/api/results/{task_id}/{result['id']}", json={"title": "Новая аннотация"}
    )
    assert patched.status_code == 200
    assert client.get(f"/api/results/{task_id}").json()["results"][0]["title"] == "Новая аннотация"


def test_exports(client, tmp_path):
    source = tmp_path / "src"
    write_docx(source / "doc.docx")
    output = tmp_path / "out"
    task_id = client.post("/api/tasks/folder", json=base_payload(source, output)).json()["id"]
    wait_terminal(client, task_id)

    csv_response = client.get(f"/api/export/{task_id}?format=csv")
    assert csv_response.status_code == 200
    assert "Аннотация" in csv_response.content.decode("utf-8-sig")

    xlsx_response = client.get(f"/api/export/{task_id}?format=xlsx")
    assert xlsx_response.status_code == 200
    assert xlsx_response.content[:2] == b"PK"

    txt_response = client.get(f"/api/export/{task_id}?format=txt")
    assert txt_response.status_code == 200
    assert "РЕЗУЛЬТАТЫ" in txt_response.content.decode("utf-8")


def test_single_file_upload(client):
    response = client.post(
        "/api/tasks/file",
        files={"file": ("Договор.docx", make_docx_bytes(), "application/octet-stream")},
        data={
            "translate_model": MODELS[0],
            "annotate_model": MODELS[1],
            "review_model": MODELS[2],
            "enable_translation": "false",
            "enable_review": "false",
        },
    )
    assert response.status_code == 202, response.text
    snapshot = wait_terminal(client, response.json()["id"])
    assert snapshot["status"] == "completed"
    assert snapshot["kind"] == "file"

    results = client.get(f"/api/results/{snapshot['id']}").json()["results"]
    assert len(results) == 1
    assert results[0]["status"] == "success"


def test_regenerate_endpoint(client, tmp_path):
    source = tmp_path / "src"
    write_docx(source / "doc.docx")
    output = tmp_path / "out"
    task_id = client.post("/api/tasks/folder", json=base_payload(source, output)).json()["id"]
    wait_terminal(client, task_id)
    result = client.get(f"/api/results/{task_id}").json()["results"][0]

    response = client.post(
        f"/api/results/{task_id}/{result['id']}/regenerate",
        json=base_payload(source, output),
    )
    assert response.status_code == 200, response.text
    assert response.json()["result"]["title"].startswith("Аннотация тестового")


def test_chat_endpoint(client, tmp_path):
    source = tmp_path / "src"
    write_docx(source / "doc.docx", "Договор поставки оборудования Starlink.")
    output = tmp_path / "out"
    task_id = client.post("/api/tasks/folder", json=base_payload(source, output)).json()["id"]
    wait_terminal(client, task_id)
    result = client.get(f"/api/results/{task_id}").json()["results"][0]

    history = client.get(f"/api/results/{task_id}/{result['id']}/chat")
    assert history.status_code == 200
    assert history.json()["messages"] == []

    payload = {
        **base_payload(source, output),
        "message": "Что сказано про Starlink?",
        "mode": "deep",
    }
    reply = client.post(f"/api/results/{task_id}/{result['id']}/chat", json=payload)
    assert reply.status_code == 200, reply.text
    assert "Starlink" in reply.json()["reply"] or "поставка" in reply.json()["reply"]
    assert reply.json()["mode"] == "deep"
    assert len(reply.json()["messages"]) == 2

    stored = client.get(f"/api/results/{task_id}/{result['id']}/chat").json()
    assert len(stored["messages"]) == 2
    assert stored["messages"][0]["role"] == "user"

    cleared = client.delete(f"/api/results/{task_id}/{result['id']}/chat")
    assert cleared.status_code == 200
    assert client.get(f"/api/results/{task_id}/{result['id']}/chat").json()["messages"] == []

    empty = client.post(
        f"/api/results/{task_id}/{result['id']}/chat",
        json={**base_payload(source, output), "message": "   "},
    )
    assert empty.status_code == 422


def test_folder_validation(client, tmp_path):
    source = tmp_path / "src"
    write_docx(source / "doc.docx")

    inside = client.post(
        "/api/tasks/folder", json=base_payload(source, source / "out")
    )
    assert inside.status_code == 400
    assert "внутри исходной" in inside.json()["detail"]

    missing = client.post(
        "/api/tasks/folder",
        json=base_payload(tmp_path / "nope", tmp_path / "out2"),
    )
    assert missing.status_code == 400

    unknown_model = base_payload(source, tmp_path / "out3")
    unknown_model["annotate_model"] = "unknown-model"
    assert client.post("/api/tasks/folder", json=unknown_model).status_code == 400

    empty_model = base_payload(source, tmp_path / "out4")
    empty_model["review_model"] = "   "
    assert client.post("/api/tasks/folder", json=empty_model).status_code == 422


def test_folder_task_limit(client, tmp_path, monkeypatch):
    source = tmp_path / "src"
    write_docx(source / "doc.docx")
    monkeypatch.setattr(
        app_module.store, "active_tasks", lambda: [object()] * app_module.settings.max_active_tasks
    )
    response = client.post(
        "/api/tasks/folder", json=base_payload(source, tmp_path / "out")
    )
    assert response.status_code == 429


def test_file_upload_validation(client):
    response = client.post(
        "/api/tasks/file",
        files={"file": ("notes.txt", b"hello", "text/plain")},
        data={
            "translate_model": MODELS[0],
            "annotate_model": MODELS[1],
            "review_model": MODELS[2],
        },
    )
    assert response.status_code == 415


def test_unknown_task(client):
    assert client.get("/api/tasks/nope").status_code == 404
    assert client.post("/api/tasks/nope/cancel").status_code == 404
    assert client.get("/api/results/nope").status_code == 404


def test_prompts_api(client):
    initial = client.get("/api/prompts")
    assert initial.status_code == 200
    assert "translate" in initial.json()["prompts"]

    try:
        saved = client.put(
            "/api/prompts/translate",
            json={"content": "Переведи текст:\n{{ text }}"},
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["prompts"]["translate"]["overridden"] is True

        invalid = client.put(
            "/api/prompts/translate", json={"content": "{{ no_such_variable }}"}
        )
        assert invalid.status_code == 400

        reset = client.delete("/api/prompts/translate")
        assert reset.status_code == 200
        assert reset.json()["prompts"]["translate"]["overridden"] is False
    finally:
        client.delete("/api/prompts/translate")


def test_browse_endpoint(client, tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    response = client.get(f"/api/browse?path={tmp_path}")
    assert response.status_code == 200
    payload = response.json()
    names = [item["name"] for item in payload["items"]]
    assert names == ["a", "b"]
    assert payload["parent"]


def test_spreadsheet_formula_is_neutralized():
    assert app_module._spreadsheet_safe("=1+1") == "'=1+1"
    assert app_module._spreadsheet_safe("+7") == "'+7"
    assert app_module._spreadsheet_safe("@cmd") == "'@cmd"
    assert app_module._spreadsheet_safe("обычный текст") == "обычный текст"


def test_foreign_host_is_rejected(client):
    response = client.get("/api/config", headers={"host": "evil.example"})
    assert response.status_code == 403


def test_foreign_origin_post_is_rejected(client, tmp_path):
    source = tmp_path / "src"
    write_docx(source / "doc.docx")
    response = client.post(
        "/api/tasks/folder",
        json=base_payload(source, tmp_path / "out"),
        headers={"origin": "http://evil.example"},
    )
    assert response.status_code == 403

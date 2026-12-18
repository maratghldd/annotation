"""Веб-приложение «Аннотирование документов».

Только локальная Ollama. Задачи выполняются в одном фоновом потоке,
интерфейс опрашивает статус и получает новые строки журнала.
"""
from __future__ import annotations

import csv
import io
import logging
import os
import re
import shutil
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import List, Literal, Optional, Tuple
from urllib.parse import urlparse

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field, field_validator

from config import APP_NAME, APP_VERSION, settings
from core import (
    SUPPORTED_EXTENSIONS,
    TERMINAL_STATUSES,
    DocumentAnalyzer,
    ModelSet,
    NullReporter,
    OllamaClient,
    OllamaError,
    OllamaUnavailable,
    PipelineError,
    PipelineOptions,
    PromptError,
    PromptStore,
    TaskRunner,
    TaskStore,
    run_file_job,
    run_folder_job,
    write_report,
)
from core.chat import (
    build_chat_context,
    build_deep_context,
    clean_chat_reply,
    detect_chat_mode,
    format_chat_history,
    is_followup_question,
)
from core.processing import DocumentProcessor
from core.prompts import PROMPT_NAMES
from core.tasks import Task

logging.basicConfig(
    level=getattr(logging, settings.log_level, logging.INFO),
    format="%(asctime)s  %(levelname)-7s %(name)s: %(message)s",
)
logger = logging.getLogger("annotator")

settings.ensure_dirs()
store = TaskStore(settings.uploads_dir, ttl_seconds=settings.task_ttl_hours * 3600)
runner = TaskRunner(store)
prompts = PromptStore(settings.prompts_dir, settings.prompt_overrides_dir)
templates = Jinja2Templates(directory=str(settings.templates_dir))


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings.ensure_dirs()
    store.cleanup_uploads()
    runner.start()
    logger.info(
        "Сервер запущен. Ollama: %s, keep_alive: %s",
        settings.ollama_url,
        settings.keep_alive or "по умолчанию",
    )
    try:
        yield
    finally:
        try:
            runner.stop()
        except KeyboardInterrupt:
            runner.stop(0)
        logger.info("Сервер остановлен.")


app = FastAPI(title=APP_NAME, version=APP_VERSION, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(settings.static_dir)), name="static")


# ------------------------------------------------------------------ защита

_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "testserver"}
_ALLOWED_HOSTS = _LOCAL_HOSTS | {
    host.strip().lower()
    for host in os.environ.get("ALLOWED_HOSTS", "").split(",")
    if host.strip()
}


@app.middleware("http")
async def guard_local_requests(request: Request, call_next):
    """Не пускаем чужие Host/Origin: защита от DNS rebinding и CSRF."""
    host = (request.url.hostname or "").lower()
    if host not in _ALLOWED_HOSTS:
        return JSONResponse(
            status_code=403,
            content={"detail": "Недопустимый Host. Сервер принимает только локальные запросы."},
        )

    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("origin")
        if origin:
            origin_host = (urlparse(origin).hostname or "").lower()
            if origin_host not in _ALLOWED_HOSTS:
                return JSONResponse(
                    status_code=403,
                    content={"detail": "Запрос с чужого Origin отклонён."},
                )

    return await call_next(request)


# --------------------------------------------------------------------- модели


class ModelsPayload(BaseModel):
    translate_model: str = Field(..., min_length=1, max_length=200)
    annotate_model: str = Field(..., min_length=1, max_length=200)
    review_model: str = Field(..., min_length=1, max_length=200)

    @field_validator("translate_model", "annotate_model", "review_model")
    @classmethod
    def _strip_model(cls, value: str) -> str:
        value = (value or "").strip()
        if not value:
            raise ValueError("Выберите модель для каждого этапа")
        return value


class PipelinePayload(BaseModel):
    enable_translation: Optional[bool] = None
    enable_review: Optional[bool] = None
    max_annotation_chars: Optional[int] = Field(default=None, ge=200, le=4000)
    max_review_iterations: Optional[int] = Field(default=None, ge=1, le=5)
    chunk_chars: Optional[int] = Field(default=None, ge=1000, le=20000)
    max_chunks: Optional[int] = Field(default=None, ge=1, le=200)
    fast_foreign: Optional[bool] = None


class FolderTaskPayload(ModelsPayload, PipelinePayload):
    source_folder: str = Field(..., min_length=1, max_length=1000)
    output_folder: str = Field(..., min_length=1, max_length=1000)

    @field_validator("source_folder", "output_folder")
    @classmethod
    def _clean_path(cls, value: str) -> str:
        value = (value or "").strip().strip('"').strip("'").strip()
        if not value:
            raise ValueError("Укажите путь к папке")
        return value


class ReprocessPayload(ModelsPayload, PipelinePayload):
    pass


class TitlePayload(BaseModel):
    title: str = Field(..., min_length=1, max_length=4000)

    @field_validator("title")
    @classmethod
    def _clean_title(cls, value: str) -> str:
        value = (value or "").strip()
        if not value:
            raise ValueError("Аннотация не может быть пустой")
        return value


class PromptPayload(BaseModel):
    content: str = Field(..., min_length=1, max_length=20000)


class ChatPayload(ReprocessPayload):
    message: str = Field(..., min_length=1, max_length=2000)
    mode: Literal["auto", "fast", "deep"] = "auto"

    @field_validator("message")
    @classmethod
    def _clean_message(cls, value: str) -> str:
        value = (value or "").strip()
        if not value:
            raise ValueError("Вопрос не может быть пустым")
        return value


# ------------------------------------------------------------------ утилиты


def _client(quick: bool = False) -> OllamaClient:
    return OllamaClient(
        base_url=settings.ollama_url,
        connect_timeout=2 if quick else settings.connect_timeout,
        read_timeout=5 if quick else settings.read_timeout,
        keep_alive=settings.keep_alive,
    )


def _options(payload: PipelinePayload) -> PipelineOptions:
    return PipelineOptions(
        enable_translation=(
            settings.enable_translation
            if payload.enable_translation is None
            else payload.enable_translation
        ),
        enable_review=(
            settings.enable_review if payload.enable_review is None else payload.enable_review
        ),
        max_annotation_chars=payload.max_annotation_chars or settings.max_annotation_chars,
        max_review_iterations=(
            payload.max_review_iterations or settings.max_review_iterations
        ),
        chunk_chars=payload.chunk_chars or settings.chunk_chars,
        max_chunks=payload.max_chunks or settings.max_chunks,
        direct_annotation_chars=settings.annotation_direct_chars,
        translate_workers=settings.translate_workers,
        fast_foreign=(
            settings.fast_foreign_mode
            if payload.fast_foreign is None
            else payload.fast_foreign
        ),
        cache_dir=settings.data_dir / "cache",
    )


def _models_from(payload: ModelsPayload) -> ModelSet:
    try:
        return ModelSet(
            translate=payload.translate_model,
            annotate=payload.annotate_model,
            review=payload.review_model,
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


def _ensure_models_available(models: ModelSet) -> None:
    client = _client()
    try:
        available = {model.name for model in client.list_models()}
    except OllamaUnavailable as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except OllamaError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error

    missing = [name for name in models.unique() if name not in available]
    if missing:
        raise HTTPException(
            status_code=400,
            detail=(
                "Модели не найдены в Ollama: "
                + ", ".join(missing)
                + ". Обновите список моделей или скачайте их командой ollama pull."
            ),
        )


def _ensure_task_slot() -> None:
    if len(store.active_tasks()) >= settings.max_active_tasks:
        raise HTTPException(
            status_code=429,
            detail=(
                f"Слишком много задач в очереди (максимум {settings.max_active_tasks}). "
                "Дождитесь завершения текущих."
            ),
        )


def _resolve_folder(raw_path: str, label: str) -> Path:
    path = Path(raw_path).expanduser()
    try:
        path = path.resolve()
    except OSError as error:
        raise HTTPException(status_code=400, detail=f"{label}: {error}") from error
    return path


def _validate_folder_paths(payload: FolderTaskPayload) -> Tuple[Path, Path]:
    source = _resolve_folder(payload.source_folder, "Исходная папка")
    if not source.is_dir():
        raise HTTPException(status_code=400, detail=f"Исходная папка не найдена: {source}")

    output = _resolve_folder(payload.output_folder, "Папка результатов")
    if output == source or source in output.parents:
        raise HTTPException(
            status_code=400,
            detail=(
                "Папка результатов не должна находиться внутри исходной папки: "
                "иначе созданные .docx попадут в следующую обработку."
            ),
        )
    if output.exists() and not output.is_dir():
        raise HTTPException(status_code=400, detail="Путь результатов занят файлом.")
    return source, output


def _safe_filename(raw_name: Optional[str]) -> str:
    name = Path(raw_name or "").name.strip()
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    if not name:
        return "document"
    # Зарезервированные имена Windows (CON, PRN, NUL, COM1…).
    stem = Path(name).stem.upper()
    reserved = {"CON", "PRN", "AUX", "NUL"} | {
        f"{prefix}{index}" for prefix in ("COM", "LPT") for index in range(1, 10)
    }
    if stem in reserved:
        name = "_" + name
    if len(name) > 180:
        stem = Path(name).stem[:150]
        name = stem + Path(name).suffix
    return name


def _result_path(task: Task, result: dict) -> Path:
    raw_path = (result.get("output_path") or "").strip()
    if not raw_path:
        raise HTTPException(status_code=404, detail="У результата нет файла.")
    path = Path(raw_path)
    try:
        resolved = path.resolve()
    except OSError as error:
        raise HTTPException(status_code=404, detail=f"Файл результата недоступен: {error}") from error

    root = Path(task.output_dir).resolve()
    if resolved != root and root not in resolved.parents:
        logger.warning("Запрошен файл вне папки задачи: %s", resolved)
        raise HTTPException(status_code=403, detail="Файл находится вне папки результатов.")
    if not resolved.is_file():
        raise HTTPException(status_code=404, detail="Файл результата не найден.")
    return resolved


def _get_task(task_id: str) -> Task:
    task = store.get(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Задача не найдена.")
    return task


def _get_result(task_id: str, result_id: str) -> Tuple[Task, dict]:
    task = _get_task(task_id)
    result = store.get_result(task_id, result_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Результат не найден.")
    return task, result


def _clamp(value: Optional[int], default: int, minimum: int, maximum: int) -> int:
    if value is None:
        return default
    return max(minimum, min(maximum, int(value)))


def _default_browse_root() -> Path:
    if Path.home().is_dir():
        return Path.home()
    return Path.cwd()


def _media_type_for(path: Path) -> str:
    return {
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".pdf": "application/pdf",
        ".doc": "application/msword",
    }.get(path.suffix.lower(), "application/octet-stream")


# ------------------------------------------------------------------ страницы


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    return templates.TemplateResponse(
        request,
        "index.html",
        {"app_name": APP_NAME, "version": APP_VERSION},
    )


@app.get("/api/health")
def health():
    client = _client(quick=True)
    return {
        "ok": True,
        "ollama": client.is_available(),
        "ollama_url": settings.ollama_url,
        "version": APP_VERSION,
    }


@app.get("/api/config")
def get_config():
    return {
        "app_name": APP_NAME,
        "version": APP_VERSION,
        "ollama_url": settings.ollama_url,
        "supported_extensions": list(SUPPORTED_EXTENSIONS),
        "max_upload_mb": settings.max_upload_mb,
        "defaults": {
            "enable_translation": settings.enable_translation,
            "enable_review": settings.enable_review,
            "max_annotation_chars": settings.max_annotation_chars,
            "max_review_iterations": settings.max_review_iterations,
            "chunk_chars": settings.chunk_chars,
            "max_chunks": settings.max_chunks,
        },
        "limits": {
            "max_annotation_chars": [200, 4000],
            "max_review_iterations": [1, 5],
            "chunk_chars": [1000, 20000],
            "max_chunks": [1, 200],
        },
    }


@app.get("/api/models")
def list_models():
    client = _client()
    try:
        models = client.list_models()
    except OllamaUnavailable as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except OllamaError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    return {
        "ollama_url": settings.ollama_url,
        "models": [model.to_dict() for model in models],
        "loaded": [model.name for model in models if model.loaded],
    }


# --------------------------------------------------------------------- задачи


@app.post("/api/tasks/folder", status_code=202)
def create_folder_task(payload: FolderTaskPayload):
    models = _models_from(payload)
    options = _options(payload)
    source, output = _validate_folder_paths(payload)
    _ensure_models_available(models)
    _ensure_task_slot()

    try:
        output.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise HTTPException(
            status_code=400, detail=f"Не удалось создать папку результатов: {error}"
        ) from error

    task = store.create("folder", str(source), output)
    runner.submit(
        task.id,
        lambda task_id=task.id: run_folder_job(
            store, task_id, settings, prompts, models, options
        ),
    )
    logger.info("Задача %s: папка %s → %s", task.id, source, output)
    return store.snapshot(task)


@app.post("/api/tasks/file", status_code=202)
async def create_file_task(
    file: UploadFile = File(...),
    translate_model: str = Form(...),
    annotate_model: str = Form(...),
    review_model: str = Form(...),
    enable_translation: Optional[bool] = Form(None),
    enable_review: Optional[bool] = Form(None),
    max_annotation_chars: Optional[int] = Form(None),
    max_review_iterations: Optional[int] = Form(None),
    chunk_chars: Optional[int] = Form(None),
    max_chunks: Optional[int] = Form(None),
):
    try:
        models = ModelSet(
            translate=(translate_model or "").strip(),
            annotate=(annotate_model or "").strip(),
            review=(review_model or "").strip(),
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

    options = PipelineOptions(
        enable_translation=(
            settings.enable_translation
            if enable_translation is None
            else enable_translation
        ),
        enable_review=settings.enable_review if enable_review is None else enable_review,
        max_annotation_chars=_clamp(
            max_annotation_chars, settings.max_annotation_chars, 200, 4000
        ),
        max_review_iterations=_clamp(
            max_review_iterations, settings.max_review_iterations, 1, 5
        ),
        chunk_chars=_clamp(chunk_chars, settings.chunk_chars, 1000, 20000),
        max_chunks=_clamp(max_chunks, settings.max_chunks, 1, 200),
    )

    original_name = _safe_filename(file.filename)
    suffix = Path(original_name).suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise HTTPException(
            status_code=415,
            detail="Поддерживаются только .docx, .doc и .pdf.",
        )

    _ensure_models_available(models)
    _ensure_task_slot()

    task_id = uuid.uuid4().hex
    task_dir = settings.uploads_dir / task_id
    task_dir.mkdir(parents=True, exist_ok=True)
    destination = task_dir / original_name
    limit_bytes = settings.max_upload_mb * 1024 * 1024

    try:
        total = 0
        with destination.open("wb") as handle:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > limit_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=f"Файл больше {settings.max_upload_mb} МБ.",
                    )
                handle.write(chunk)
        if total == 0:
            raise HTTPException(status_code=400, detail="Загружен пустой файл.")
    except HTTPException:
        shutil.rmtree(task_dir, ignore_errors=True)
        raise
    except OSError as error:
        shutil.rmtree(task_dir, ignore_errors=True)
        raise HTTPException(
            status_code=500, detail=f"Не удалось сохранить файл: {error}"
        ) from error
    finally:
        await file.close()

    task = store.create(
        "file",
        original_name,
        task_dir / "output",
        task_id=task_id,
    )
    runner.submit(
        task.id,
        lambda task_id=task.id: run_file_job(
            store,
            task_id,
            settings,
            prompts,
            models,
            options,
            destination,
            original_name,
        ),
    )
    logger.info("Задача %s: файл %s", task.id, original_name)
    return store.snapshot(task)


@app.get("/api/tasks/{task_id}")
def get_task(task_id: str, log_from: int = 0, log_after: int = 0):
    task = _get_task(task_id)
    return store.snapshot(task, log_from=log_from, log_after=log_after)


@app.post("/api/tasks/{task_id}/cancel")
def cancel_task(task_id: str):
    task = _get_task(task_id)
    if task.status in TERMINAL_STATUSES:
        raise HTTPException(status_code=409, detail="Задача уже завершена.")
    if not store.request_cancel(task_id):
        raise HTTPException(status_code=409, detail="Не удалось остановить задачу.")
    return store.snapshot(task)


# ------------------------------------------------------------------ результаты


@app.get("/api/results/{task_id}")
def get_results(task_id: str):
    task = _get_task(task_id)
    snapshot = store.snapshot(task, log_from=10 ** 9)
    return {
        "task": snapshot,
        "results": store.list_results(task_id),
    }


@app.get("/api/files/{task_id}/{result_id}")
def download_file(task_id: str, result_id: str):
    task, result = _get_result(task_id, result_id)
    if result.get("status") != "success":
        raise HTTPException(status_code=409, detail="Для этого файла нет результата.")
    path = _result_path(task, result)
    return FileResponse(
        path,
        media_type=_media_type_for(path),
        filename=result.get("file_name") or path.name,
    )


@app.patch("/api/results/{task_id}/{result_id}")
def update_title(task_id: str, result_id: str, payload: TitlePayload):
    _get_result(task_id, result_id)
    updated = store.update_result(task_id, result_id, {"title": payload.title})
    if updated is None:
        raise HTTPException(status_code=404, detail="Результат не найден.")
    write_report(store, task_id)
    return {"result": updated}


# --------------------------------------------------------------- чат по файлу


@app.get("/api/results/{task_id}/{result_id}/chat")
def get_result_chat(task_id: str, result_id: str):
    _, result = _get_result(task_id, result_id)
    if result.get("status") != "success":
        raise HTTPException(
            status_code=409, detail="Чат доступен только для обработанных документов."
        )
    return {
        "messages": store.get_chat(task_id, result_id),
        "title": result.get("title") or "",
        "file_name": result.get("relative_path") or result.get("original_name") or "",
    }


@app.post("/api/results/{task_id}/{result_id}/chat")
def ask_result_chat(task_id: str, result_id: str, payload: ChatPayload):
    task, result = _get_result(task_id, result_id)
    if result.get("status") != "success":
        raise HTTPException(
            status_code=409, detail="Чат доступен только для обработанных документов."
        )

    question = payload.message.strip()
    models = _models_from(payload)
    _ensure_models_available(models)
    path = _result_path(task, result)

    history = store.get_chat(task_id, result_id)
    last_user = next(
        (
            message.get("content", "")
            for message in reversed(history)
            if message.get("role") == "user"
        ),
        "",
    )
    retrieval_query = f"{question} {last_user}".strip()

    if payload.mode == "auto":
        mode = detect_chat_mode(question)
        if mode == "fast" and last_user and is_followup_question(question):
            mode = detect_chat_mode(last_user)
    else:
        mode = payload.mode

    context = ""
    try:
        text = _processor(NullReporter()).extract_text(path)
        if mode == "deep":
            context = build_deep_context(
                text,
                digests=result.get("digests") or "",
                budget_chars=settings.chat_deep_context_chars,
            )
        else:
            context = build_chat_context(
                text, retrieval_query, budget_chars=settings.chat_context_chars
            )
    except (PipelineError, OSError) as error:
        logger.warning("Не удалось прочитать документ для чата: %s", error)

    total_chunks = result.get("total_chunks") or result.get("chunks") or 0
    truncated = bool(result.get("truncated"))
    coverage = (
        f"В документе {total_chunks} фрагментов; "
        + (
            "аннотация построена не по всему документу."
            if truncated
            else "аннотация построена по всему документу."
        )
    )
    if mode == "deep":
        mode_instruction = (
            "РЕЖИМ: ГЛУБОКИЙ ОБЗОР.\n"
            "Нужен связный обзор всего документа, а не поиск готового раздела. "
            "Ниже дана сводка по всему документу и/или выбранные фрагменты. "
            "Сделай пересказ, аннотацию или анализ сам: выдели главную мысль, "
            "ключевые события, контекст и выводы. Не копируй сохранённую "
            "аннотацию и не ограничивайся списком фактов. Не делай вывод, что "
            "аннотация вымышлена, если её фактов нет в показанной выборке: "
            "проверь по сводке."
        )
    else:
        mode_instruction = (
            "РЕЖИМ: БЫСТРЫЙ ОТВЕТ.\n"
            "Ниже показана выборка фрагментов, а не весь документ. Отвечай на "
            "точечный вопрос точно и коротко. Если нужен факт, цифра или "
            "цитата — дай их. Не утверждай, что чего-то нет в документе, если "
            "этого нет в выборке; говори «в показанных фрагментах»."
        )
    mode_instruction = f"{mode_instruction}\n{coverage}"

    history_text = (
        format_chat_history(history, settings.chat_history_messages) or "—"
    )

    try:
        prompt = prompts.render(
            "chat",
            annotation=result.get("title") or "—",
            context=context or "—",
            history=history_text,
            question=question,
            mode_instruction=mode_instruction,
        )
    except PromptError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error

    client = _client()
    try:
        reply = client.generate(
            models.annotate,
            prompt,
            temperature=0.35 if mode == "deep" else 0.3,
            num_predict=(
                settings.chat_deep_reply_tokens
                if mode == "deep"
                else settings.chat_reply_tokens
            ),
        )
    except OllamaUnavailable as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except OllamaError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error

    reply = clean_chat_reply(reply)
    if not reply:
        raise HTTPException(status_code=422, detail="Модель вернула пустой ответ.")

    store.append_chat(task_id, result_id, "user", question)
    store.append_chat(task_id, result_id, "assistant", reply)
    return {
        "reply": reply,
        "messages": store.get_chat(task_id, result_id),
        "mode": mode,
    }


@app.delete("/api/results/{task_id}/{result_id}/chat")
def clear_result_chat(task_id: str, result_id: str):
    _get_result(task_id, result_id)
    store.clear_chat(task_id, result_id)
    return {"ok": True, "messages": []}


@app.post("/api/results/{task_id}/{result_id}/regenerate")
def regenerate_result(task_id: str, result_id: str, payload: ReprocessPayload):
    task, result = _get_result(task_id, result_id)
    path = _result_path(task, result)
    models = _models_from(payload)
    options = _options(payload)
    _ensure_models_available(models)

    reporter = NullReporter(
        lambda message: logger.debug("[%s/%s] %s", task_id, result_id, message)
    )
    analyzer = DocumentAnalyzer(
        client=_client(),
        prompts=prompts,
        models=models,
        options=options,
        processor=_processor(reporter),
    )
    fresh = analyzer.analyze_existing(path, reporter)
    if fresh.status != "success":
        raise HTTPException(
            status_code=422,
            detail=fresh.error or "Не удалось перегенерировать аннотацию.",
        )

    updated = store.update_result(
        task_id,
        result_id,
        {
            "title": fresh.title,
            "review_status": fresh.review_status,
            "review_report": fresh.review_report,
            "chars": fresh.chars,
            "chunks": fresh.chunks,
            "duration_s": fresh.duration_s,
        },
    )
    write_report(store, task_id)
    return {"result": updated}


@app.post("/api/results/{task_id}/{result_id}/fix")
def fix_result(task_id: str, result_id: str, payload: ReprocessPayload):
    task, result = _get_result(task_id, result_id)
    path = _result_path(task, result)
    issues = (result.get("review_report") or "").strip()
    if not issues:
        raise HTTPException(status_code=400, detail="Нет замечаний для исправления.")

    models = _models_from(payload)
    options = _options(payload)
    _ensure_models_available(models)

    reporter = NullReporter(
        lambda message: logger.debug("[%s/%s] %s", task_id, result_id, message)
    )
    analyzer = DocumentAnalyzer(
        client=_client(),
        prompts=prompts,
        models=models,
        options=options,
        processor=_processor(reporter),
    )
    fresh = analyzer.fix_existing(path, result.get("title") or "", issues, reporter)
    if fresh.status != "success":
        raise HTTPException(
            status_code=422,
            detail=fresh.error or "Не удалось исправить аннотацию.",
        )

    updated = store.update_result(
        task_id,
        result_id,
        {
            "title": fresh.title,
            "review_status": fresh.review_status,
            "review_report": fresh.review_report,
            "duration_s": fresh.duration_s,
        },
    )
    write_report(store, task_id)
    return {"result": updated}


def _processor(reporter: NullReporter) -> DocumentProcessor:
    return DocumentProcessor(
        log=reporter.log,
        max_pdf_pages=settings.max_pdf_pages,
        ocr_lang=settings.ocr_lang,
        ocr_dpi=settings.ocr_dpi,
        max_files=settings.max_files_per_task,
    )


# -------------------------------------------------------------------- экспорт


def _status_label(status: Optional[str]) -> str:
    return "прочитан" if status == "success" else "ошибка"


def _review_label(status: Optional[str]) -> str:
    return {
        "passed": "пройдена",
        "warnings": "есть замечания",
        "skipped": "не проводилась",
    }.get(status or "", "—")


def _spreadsheet_safe(value: object) -> str:
    """Защита от формул в CSV/Excel (инъекция через текст документа)."""
    text = str(value) if value is not None else ""
    if text[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


@app.get("/api/export/{task_id}")
def export_results(task_id: str, format: str = "txt"):
    task = _get_task(task_id)
    results = store.list_results(task_id)
    if not results:
        raise HTTPException(status_code=409, detail="Нет результатов для экспорта.")

    fmt = (format or "txt").lower()
    if fmt == "csv":
        return _export_csv(task, results)
    if fmt in ("xlsx", "excel"):
        return _export_xlsx(task, results)
    if fmt == "txt":
        return _export_txt(task, results)
    raise HTTPException(status_code=400, detail="Поддерживаются форматы csv, xlsx и txt.")


def _export_csv(task: Task, results: List[dict]) -> StreamingResponse:
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";")
    writer.writerow(
        ["Путь", "Файл", "Аннотация", "Статус", "Проверка", "Отчёт проверки", "Ошибка"]
    )
    for item in results:
        writer.writerow(
            [
                _spreadsheet_safe(item.get("relative_path")),
                _spreadsheet_safe(item.get("file_name")),
                _spreadsheet_safe(item.get("title")),
                _status_label(item.get("status")),
                _review_label(item.get("review_status")),
                _spreadsheet_safe(item.get("review_report")),
                _spreadsheet_safe(item.get("error")),
            ]
        )
    data = ("\ufeff" + buffer.getvalue()).encode("utf-8")
    return StreamingResponse(
        iter([data]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=annotations.csv"},
    )


def _export_xlsx(task: Task, results: List[dict]) -> Response:
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font
        from openpyxl.utils import get_column_letter
    except ImportError as error:  # pragma: no cover
        raise HTTPException(
            status_code=500, detail="Не установлен openpyxl: pip install openpyxl"
        ) from error

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Аннотации"
    headers = ["№", "Путь", "Файл", "Аннотация", "Статус", "Проверка", "Отчёт", "Ошибка"]
    sheet.append(headers)
    for cell in sheet[1]:
        cell.font = Font(bold=True)
        cell.alignment = Alignment(vertical="center")

    for index, item in enumerate(results, start=1):
        sheet.append(
            [
                index,
                _spreadsheet_safe(item.get("relative_path")),
                _spreadsheet_safe(item.get("file_name")),
                _spreadsheet_safe(item.get("title")),
                _status_label(item.get("status")),
                _review_label(item.get("review_status")),
                _spreadsheet_safe(item.get("review_report")),
                _spreadsheet_safe(item.get("error")),
            ]
        )

    widths = [5, 40, 30, 80, 12, 16, 60, 30]
    for index, width in enumerate(widths, start=1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for row in sheet.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)

    buffer = io.BytesIO()
    workbook.save(buffer)
    buffer.seek(0)
    return Response(
        content=buffer.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=annotations.xlsx"},
    )


def _export_txt(task: Task, results: List[dict]) -> StreamingResponse:
    lines = [
        "РЕЗУЛЬТАТЫ АННОТИРОВАНИЯ ДОКУМЕНТОВ",
        f"Источник: {task.source}",
        f"Папка результатов: {task.output_dir}",
        "=" * 70,
        "",
    ]
    for index, item in enumerate(results, start=1):
        lines.append(f"[{index}] {item.get('relative_path') or item.get('file_name')}")
        if item.get("status") == "success":
            lines.append(f"Аннотация: {item.get('title') or ''}")
            lines.append(f"Проверка: {_review_label(item.get('review_status'))}")
        else:
            lines.append(f"ОШИБКА: {item.get('error') or 'не удалось обработать'}")
        lines.append("-" * 60)
        lines.append("")

    data = "\n".join(lines).encode("utf-8")
    return StreamingResponse(
        iter([data]),
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=annotations.txt"},
    )


# -------------------------------------------------------------------- промпты


@app.get("/api/prompts")
def get_prompts():
    return {"prompts": prompts.describe()}


@app.put("/api/prompts/{name}")
def save_prompt(name: str, payload: PromptPayload):
    if name not in PROMPT_NAMES:
        raise HTTPException(status_code=404, detail="Промпт не найден.")
    try:
        prompts.save(name, payload.content)
    except PromptError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    return {"prompts": prompts.describe()}


@app.delete("/api/prompts/{name}")
def reset_prompt(name: str):
    if name not in PROMPT_NAMES:
        raise HTTPException(status_code=404, detail="Промпт не найден.")
    prompts.reset(name)
    return {"prompts": prompts.describe()}


# ------------------------------------------------------------- файловая система


@app.get("/api/browse")
def browse(path: str = ""):
    if path.strip():
        root = Path(path).expanduser()
        try:
            root = root.resolve()
        except OSError:
            root = _default_browse_root()
        if not root.is_dir():
            root = _default_browse_root()
    else:
        root = _default_browse_root()

    items = []
    error_message: Optional[str] = None
    try:
        children = sorted(root.iterdir(), key=lambda item: item.name.casefold())
        for child in children:
            if child.name.startswith("."):
                continue
            try:
                if not child.is_dir():
                    continue
            except OSError:
                continue
            items.append({"name": child.name, "path": str(child)})
            if len(items) >= 500:
                break
    except PermissionError:
        error_message = "Нет доступа к папке."
    except OSError as error:
        error_message = f"Не удалось прочитать папку: {error}"

    parent = root.parent if root.parent != root else None
    return {
        "path": str(root),
        "parent": str(parent) if parent else None,
        "items": items,
        "error": error_message,
    }


# ------------------------------------------------------------------ обработчики


@app.exception_handler(RequestValidationError)
async def validation_handler(_, exc: RequestValidationError):
    messages = []
    for error in exc.errors():
        location = ".".join(str(part) for part in error.get("loc", []) if part not in ("body", "query", "path"))
        message = error.get("msg", "неверное значение")
        messages.append(f"{location}: {message}" if location else message)
    return JSONResponse(status_code=422, content={"detail": "; ".join(messages)})


@app.exception_handler(Exception)
async def unhandled_handler(_, exc: Exception):
    logger.exception("Необработанная ошибка", exc_info=exc)
    return JSONResponse(
        status_code=500,
        content={"detail": "Внутренняя ошибка сервера. Подробности в журнале."},
    )

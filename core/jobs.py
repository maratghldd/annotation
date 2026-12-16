"""Фоновые задачи: обход папки и обработка одного файла."""
from __future__ import annotations

import logging
import threading
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from config import Settings

from .errors import Cancelled, OllamaError, PipelineError
from .ollama import ModelSet, OllamaClient
from .pipeline import DocumentAnalyzer, PipelineOptions
from .processing import DocumentProcessor
from .prompts import PromptStore
from .tasks import (
    FileReporter,
    Task,
    TaskReporter,
    TaskStore,
)

logger = logging.getLogger(__name__)

REPORT_FILENAME = "результаты_аннотирования.txt"


# --------------------------------------------------------------------- задачи


def run_folder_job(
    store: TaskStore,
    task_id: str,
    settings: Settings,
    prompts: PromptStore,
    models: ModelSet,
    options: PipelineOptions,
) -> None:
    task = store.get(task_id)
    if task is None:
        return

    reporter = TaskReporter(store, task_id)
    processor = DocumentProcessor(
        log=reporter.log,
        max_pdf_pages=settings.max_pdf_pages,
        ocr_lang=settings.ocr_lang,
        ocr_dpi=settings.ocr_dpi,
        max_files=settings.max_files_per_task,
    )
    source = Path(task.source)

    reporter.log(f"Поиск документов в {source}")
    try:
        files = processor.find_files(
            source,
            limit=settings.max_files_per_task,
            cancel=lambda: store.is_cancelled(task_id),
        )
    except OSError as error:
        raise PipelineError(f"Не удалось прочитать папку: {error}") from error

    store.set_counts(task_id, len(files), 0)
    if not files:
        reporter.log("В папке нет файлов .docx, .doc или .pdf.")
        return

    if len(files) >= settings.max_files_per_task:
        reporter.log(
            f"Достигнут лимит {settings.max_files_per_task} файлов, "
            "остальные документы пропущены."
        )

    reporter.log(f"Найдено файлов: {len(files)}")
    documents: List[Tuple[Path, Path]] = []
    for path in files:
        try:
            documents.append((path, path.relative_to(source)))
        except ValueError:
            documents.append((path, Path(path.name)))

    _execute(store, task_id, settings, prompts, models, options, documents, processor)


def run_file_job(
    store: TaskStore,
    task_id: str,
    settings: Settings,
    prompts: PromptStore,
    models: ModelSet,
    options: PipelineOptions,
    source_path: Path,
    relative_name: str,
) -> None:
    if store.get(task_id) is None:
        return
    store.set_counts(task_id, 1, 0)
    reporter = TaskReporter(store, task_id)
    reporter.log(f"Анализ файла: {relative_name}")
    processor = DocumentProcessor(
        log=reporter.log,
        max_pdf_pages=settings.max_pdf_pages,
        ocr_lang=settings.ocr_lang,
        ocr_dpi=settings.ocr_dpi,
        max_files=settings.max_files_per_task,
    )
    _execute(
        store,
        task_id,
        settings,
        prompts,
        models,
        options,
        [(source_path, Path(relative_name))],
        processor,
    )


# ------------------------------------------------------------------ выполнение


def _execute(
    store: TaskStore,
    task_id: str,
    settings: Settings,
    prompts: PromptStore,
    models: ModelSet,
    options: PipelineOptions,
    documents: List[Tuple[Path, Path]],
    processor: DocumentProcessor,
) -> None:
    task = store.get(task_id)
    if task is None:
        return

    reporter = TaskReporter(store, task_id)
    output_root = Path(task.output_dir)
    try:
        output_root.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise PipelineError(f"Не удалось создать папку результатов: {error}") from error

    client = OllamaClient(
        base_url=settings.ollama_url,
        connect_timeout=settings.connect_timeout,
        read_timeout=settings.read_timeout,
        keep_alive=settings.keep_alive,
    )

    reporter.log("Подготовка моделей")
    for model in models.unique():
        try:
            client.warm_up(model)
            reporter.log(f"Модель «{model}» готова")
        except OllamaError as error:
            # Не прерываемся: ошибка проявится при генерации с понятным текстом.
            reporter.log(f"Не удалось прогреть модель «{model}»: {error}")

    analyzer = DocumentAnalyzer(
        client=client,
        prompts=prompts,
        models=models,
        options=options,
        processor=processor,
        on_file_created=lambda path: store.add_created_file(task_id, str(path)),
    )

    total = len(documents)
    prefetched: Dict[int, tuple] = {}

    def start_prefetch(index: int) -> None:
        if index >= total:
            return
        path, relative = documents[index]
        box: dict = {}

        def work() -> None:
            try:
                prefetch_processor = DocumentProcessor(
                    log=lambda message: None,
                    max_pdf_pages=settings.max_pdf_pages,
                    ocr_lang=settings.ocr_lang,
                    ocr_dpi=settings.ocr_dpi,
                    max_files=settings.max_files_per_task,
                )
                prepared = prefetch_processor.prepare(path, output_root, relative)
                store.add_created_file(task_id, str(prepared))
                text = prefetch_processor.extract_text(prepared)
                box["prepared"] = prepared
                box["text"] = text
                box["ocr_used"] = prefetch_processor.ocr_used
            except Exception as error:
                box["error"] = error

        thread = threading.Thread(
            target=work, name=f"annotator-prefetch-{index}", daemon=True
        )
        thread.start()
        prefetched[index] = (thread, box)

    try:
        for index, (path, relative) in enumerate(documents):
            if store.is_cancelled(task_id):
                raise Cancelled()

            reporter.log(f"[{index + 1}/{total}] {relative}")
            file_reporter = FileReporter(reporter, index, total)
            if index + 1 < total:
                start_prefetch(index + 1)
            current = prefetched.pop(index, None)
            if current is not None:
                thread, box = current
                thread.join()
                if "error" not in box:
                    result = analyzer.analyze(
                        path,
                        output_root,
                        relative,
                        file_reporter,
                        prepared_path=box.get("prepared"),
                        prepared_text=box.get("text"),
                        prepared_ocr=bool(box.get("ocr_used")),
                    )
                else:
                    result = analyzer.analyze(
                        path, output_root, relative, file_reporter
                    )
            else:
                result = analyzer.analyze(path, output_root, relative, file_reporter)

            store.add_result(task_id, result.to_dict())
            store.set_counts(task_id, total, index + 1)
            reporter.progress((index + 1) / total)

            if result.status == "success":
                reporter.log(f"   Готово за {result.duration_s} с: {_short(result.title)}")
            else:
                reporter.log(f"   Пропущено: {result.error}")
    finally:
        for thread, _ in prefetched.values():
            thread.join()

    _write_report(store, task_id)
    reporter.log(_summary(store, task_id))


def _short(text: str, limit: int = 120) -> str:
    text = (text or "").strip().replace("\n", " ")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _summary(store: TaskStore, task_id: str) -> str:
    results = store.list_results(task_id)
    success = sum(1 for item in results if item.get("status") == "success")
    errors = len(results) - success
    text = f"Обработка завершена: успешно {success}, с ошибками {errors}."
    if store.is_cancelled(task_id):
        text = "Обработка остановлена."
    return text


# --------------------------------------------------------------------- отчёт


def report_path(task: Task) -> Path:
    return Path(task.output_dir) / REPORT_FILENAME


def _write_report(store: TaskStore, task_id: str) -> Optional[Path]:
    task = store.get(task_id)
    if task is None:
        return None

    results = store.list_results(task_id)
    lines: List[str] = [
        "РЕЗУЛЬТАТЫ АННОТИРОВАНИЯ ДОКУМЕНТОВ",
        f"Источник: {task.source}",
        f"Сформировано: {datetime.now().strftime('%d.%m.%Y %H:%M')}",
    ]
    success = sum(1 for item in results if item.get("status") == "success")
    lines.append(f"Файлов: {len(results)}, успешно: {success}, с ошибками: {len(results) - success}")
    lines.append("=" * 70)
    lines.append("")

    for index, item in enumerate(results, start=1):
        lines.append(f"[{index}] {item.get('relative_path') or item.get('original_name')}")
        if item.get("status") == "success":
            lines.append(f"    Аннотация: {item.get('title', '')}")
            review = item.get("review_status")
            review_label = {
                "passed": "пройдена",
                "warnings": "есть замечания",
                "skipped": "не проводилась",
            }.get(review, review or "—")
            lines.append(f"    Проверка: {review_label}")
            total_chunks = item.get("total_chunks") or item.get("chunks") or 0
            if total_chunks:
                mode = (
                    "иерархическая сводка"
                    if item.get("hierarchical")
                    else "конспекты фрагментов"
                )
                lines.append(f"    Обработка: {mode}, фрагментов: {total_chunks}")
            if item.get("truncated"):
                lines.append("    Внимание: документ обработан не полностью.")
        else:
            lines.append(f"    ОШИБКА: {item.get('error') or 'не удалось обработать'}")
        lines.append("")

    path = report_path(task)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines), encoding="utf-8")
    except OSError as error:
        logger.warning("Не удалось записать отчёт %s: %s", path, error)
        return None

    store.add_created_file(task_id, str(path))
    return path


def write_report(store: TaskStore, task_id: str) -> Optional[Path]:
    """Публичная обёртка: пересобрать текстовый отчёт (например, после правки)."""
    task = store.get(task_id)
    if task is None or task.status != "completed":
        return None
    return _write_report(store, task_id)

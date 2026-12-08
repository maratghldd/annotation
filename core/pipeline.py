"""Pipeline обработки документа: перевод → аннотация → проверка."""
from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional, Protocol, Tuple

from .errors import Cancelled, OllamaError, PipelineError
from .language import detect_language
from .ollama import ModelSet, OllamaClient
from .processing import DocumentProcessor
from .prompts import PromptStore
from .review import STATUS_PASSED, STATUS_UNPARSED, parse_review
from .text import clamp_text, clean_annotation, normalize_text, split_chunks

logger = logging.getLogger(__name__)


class Reporter(Protocol):
    @property
    def cancelled(self) -> bool: ...

    def log(self, message: str) -> None: ...

    def progress(self, value: float) -> None: ...


@dataclass(frozen=True)
class PipelineOptions:
    enable_translation: bool = True
    enable_review: bool = True
    max_annotation_chars: int = 800
    max_review_iterations: int = 2
    chunk_chars: int = 6000
    max_chunks: int = 12


@dataclass
class AnalysisResult:
    id: str
    file_name: str
    original_name: str
    relative_path: str
    title: str = ""
    status: str = "success"
    error: Optional[str] = None
    review_status: str = "skipped"
    review_report: str = ""
    output_path: str = ""
    chars: int = 0
    chunks: int = 0
    ocr_used: bool = False
    duration_s: float = 0.0

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "file_name": self.file_name,
            "original_name": self.original_name,
            "relative_path": self.relative_path,
            "title": self.title,
            "status": self.status,
            "error": self.error,
            "review_status": self.review_status,
            "review_report": self.review_report,
            "output_path": self.output_path,
            "chars": self.chars,
            "chunks": self.chunks,
            "ocr_used": self.ocr_used,
            "duration_s": self.duration_s,
        }


class DocumentAnalyzer:
    def __init__(
        self,
        client: OllamaClient,
        prompts: PromptStore,
        models: ModelSet,
        options: PipelineOptions,
        processor: DocumentProcessor,
        on_file_created: Optional[Callable[[Path], None]] = None,
    ) -> None:
        self.client = client
        self.prompts = prompts
        self.models = models
        self.options = options
        self.processor = processor
        self._on_file_created = on_file_created

    # ------------------------------------------------------------- публичное

    def analyze(
        self,
        source: Path,
        target_root: Path,
        relative: Path,
        reporter: Reporter,
    ) -> AnalysisResult:
        started = time.monotonic()
        result = AnalysisResult(
            id=uuid.uuid4().hex[:12],
            file_name=source.name,
            original_name=source.name,
            relative_path=str(relative),
        )
        try:
            reporter.log("Подготовка файла")
            self.processor.ocr_used = False
            prepared = self.processor.prepare(source, target_root, relative)
            result.file_name = prepared.name
            result.output_path = str(prepared)
            if self._on_file_created is not None:
                # Файл мог быть создан до отмены — сразу учитываем его для очистки.
                self._on_file_created(prepared)

            reporter.log("Чтение текста")
            text = self.processor.extract_text(prepared)
            if not normalize_text(text):
                raise PipelineError(
                    "В документе не найден текст (возможно, это скан или пустой файл)."
                )
            reporter.progress(0.08)

            title, review_status, review_report, chunks = self._run_pipeline(
                text, prepared.name, reporter
            )
            result.title = title
            result.review_status = review_status
            result.review_report = review_report
            result.chars = len(text)
            result.chunks = chunks
            result.ocr_used = self.processor.ocr_used
        except Cancelled:
            raise
        except (PipelineError, OllamaError, OSError) as error:
            result.status = "error"
            result.error = str(error)
            reporter.log(f"Ошибка: {error}")
        except Exception as error:  # noqa: BLE001 - документ не должен ронять всю папку
            logger.exception("Неожиданная ошибка при обработке %s", source)
            result.status = "error"
            result.error = f"Непредвиденная ошибка: {error}"
            reporter.log(result.error)

        result.duration_s = round(time.monotonic() - started, 1)
        reporter.progress(1.0)
        return result

    def analyze_existing(self, path: Path, reporter: Reporter) -> AnalysisResult:
        """Повторная аннотация уже подготовленного .docx."""
        started = time.monotonic()
        result = AnalysisResult(
            id=uuid.uuid4().hex[:12],
            file_name=path.name,
            original_name=path.name,
            relative_path=path.name,
            output_path=str(path),
        )
        try:
            self.processor.ocr_used = False
            text = self.processor.extract_text(path)
            if not normalize_text(text):
                raise PipelineError("В документе не найден текст.")
            title, review_status, review_report, chunks = self._run_pipeline(
                text, path.name, reporter
            )
            result.title = title
            result.review_status = review_status
            result.review_report = review_report
            result.chars = len(text)
            result.chunks = chunks
            result.ocr_used = self.processor.ocr_used
        except Cancelled:
            raise
        except (PipelineError, OllamaError, OSError) as error:
            result.status = "error"
            result.error = str(error)
        result.duration_s = round(time.monotonic() - started, 1)
        return result

    def fix_existing(
        self,
        path: Path,
        current_title: str,
        issues: str,
        reporter: Reporter,
    ) -> AnalysisResult:
        """Исправляет аннотацию по замечаниям проверки и перепроверяет её."""
        started = time.monotonic()
        result = AnalysisResult(
            id=uuid.uuid4().hex[:12],
            file_name=path.name,
            original_name=path.name,
            relative_path=path.name,
            output_path=str(path),
        )
        try:
            self.processor.ocr_used = False
            text = self.processor.extract_text(path)
            if not normalize_text(text):
                raise PipelineError("В документе не найден текст.")
            working, _, review_source = self._prepare_material(text, path.name, reporter)

            reporter.log("Исправление аннотации")
            prompt = self.prompts.render(
                "fix",
                original_text=review_source,
                annotation=current_title,
                issues=issues or "Замечания не указаны.",
                max_chars=self.options.max_annotation_chars,
            )
            fixed = clean_annotation(
                self._generate(self.models.review, prompt, reporter)
            )
            title = fixed or current_title
            if len(title) > self.options.max_annotation_chars:
                title = clamp_text(title, self.options.max_annotation_chars)

            title, status, report = self._review(review_source, title, reporter)
            result.title = title
            result.review_status = status
            result.review_report = report
            result.chars = len(text)
            result.chunks = len(working)
            result.ocr_used = self.processor.ocr_used
        except Cancelled:
            raise
        except (PipelineError, OllamaError, OSError) as error:
            result.status = "error"
            result.error = str(error)
        result.duration_s = round(time.monotonic() - started, 1)
        return result

    # -------------------------------------------------------------- этапы

    def _run_pipeline(
        self, text: str, filename: str, reporter: Reporter
    ) -> Tuple[str, str, str, int]:
        working, digest_material, review_source = self._prepare_material(
            text, filename, reporter
        )
        reporter.progress(0.55)
        title = self._annotate(working, digest_material, filename, reporter)
        reporter.progress(0.8)
        title, review_status, review_report = self._review(
            review_source, title, reporter
        )
        reporter.progress(0.95)
        return title, review_status, review_report, len(working)

    def _prepare_material(
        self, text: str, filename: str, reporter: Reporter
    ) -> Tuple[List[str], Optional[str], str]:
        text = normalize_text(text)
        if not text:
            raise PipelineError("В документе не найден текст.")

        chunks, truncated = split_chunks(
            text, self.options.chunk_chars, self.options.max_chunks
        )
        if not chunks:
            raise PipelineError("В документе не найден текст.")
        if truncated:
            reporter.log(
                f"Документ слишком длинный: обработаны первые {len(chunks)} фрагментов."
            )

        working = chunks
        if self.options.enable_translation:
            language = detect_language(text)
            if language == "ru":
                reporter.log("Текст уже на русском — перевод пропущен.")
            else:
                reporter.log("Текст не на русском — перевожу.")
                working = self._translate(chunks, filename, reporter)
                reporter.log(f"Перевод готов: {len(working)} фрагм.")

        digest_material: Optional[str] = None
        review_source = "\n\n".join(working)

        if len(working) > 1:
            reporter.log(f"Сборка конспектов фрагментов ({len(working)})")
            digest_material = self._build_digests(working, reporter)
            review_source = digest_material

        budget = max(4000, self.options.chunk_chars)
        if len(review_source) > budget:
            review_source = clamp_text(review_source, budget)
        return working, digest_material, review_source

    def _translate(
        self, chunks: List[str], filename: str, reporter: Reporter
    ) -> List[str]:
        translated: List[str] = []
        total = len(chunks)
        for index, chunk in enumerate(chunks, start=1):
            reporter.log(f"Перевод фрагмента {index} из {total}")
            prompt = self.prompts.render(
                "translate",
                filename=filename,
                part=index,
                parts=total,
                text=chunk,
            )
            try:
                result = self._generate(self.models.translate, prompt, reporter)
            except OllamaError as error:
                reporter.log(
                    f"Перевод фрагмента {index} не удался ({error}); использую оригинал."
                )
                result = chunk
            translated.append(result or chunk)
            reporter.progress(0.08 + 0.32 * index / total)
        return translated

    def _build_digests(self, chunks: List[str], reporter: Reporter) -> str:
        limit = min(600, max(300, self.options.max_annotation_chars))
        total = len(chunks)
        digests: List[str] = []
        for index, chunk in enumerate(chunks, start=1):
            prompt = self.prompts.render(
                "digest",
                part=index,
                parts=total,
                max_chars=limit,
                text=chunk,
            )
            try:
                digest = clean_annotation(
                    self._generate(self.models.annotate, prompt, reporter)
                )
            except OllamaError as error:
                reporter.log(f"Конспект фрагмента {index} не удался: {error}")
                digest = ""
            if not digest:
                digest = clamp_text(chunk, limit)
            digests.append(f"Часть {index}:\n{digest}")
            reporter.progress(0.4 + 0.15 * index / total)
        reporter.log("Конспекты готовы, формирую итоговую аннотацию")
        return "\n\n".join(digests)

    def _annotate(
        self,
        working: List[str],
        digest_material: Optional[str],
        filename: str,
        reporter: Reporter,
    ) -> str:
        material = digest_material or "\n\n".join(working)
        prompt = self.prompts.render(
            "annotate",
            filename=filename,
            max_chars=self.options.max_annotation_chars,
            text=material,
        )
        reporter.log("Создание аннотации")
        annotation = clean_annotation(
            self._generate(self.models.annotate, prompt, reporter)
        )
        if not annotation:
            raise PipelineError("Модель аннотирования вернула пустой ответ.")
        return self._fit_annotation(annotation, reporter)

    def _fit_annotation(self, annotation: str, reporter: Reporter) -> str:
        limit = self.options.max_annotation_chars
        if len(annotation) > limit:
            reporter.log(
                f"Аннотация длиннее лимита ({len(annotation)} > {limit}), обрезаю."
            )
            return clamp_text(annotation, limit)
        return annotation

    def _review(
        self, review_source: str, annotation: str, reporter: Reporter
    ) -> Tuple[str, str, str]:
        if not self.options.enable_review:
            return annotation, "skipped", "Проверка отключена."

        iterations = max(1, self.options.max_review_iterations)
        report = ""
        title = annotation

        for attempt in range(1, iterations + 1):
            reporter.log(f"Проверка аннотации (попытка {attempt} из {iterations})")
            prompt = self.prompts.render(
                "review",
                original_text=review_source,
                annotation=title,
            )
            try:
                raw = self._generate(self.models.review, prompt, reporter)
            except OllamaError as error:
                return title, "warnings", f"Проверка не выполнена: {error}"

            outcome = parse_review(raw, title)
            if outcome.annotation:
                title = outcome.annotation
            report = outcome.report

            if outcome.status == STATUS_PASSED:
                return title, "passed", report
            if outcome.status == STATUS_UNPARSED:
                return title, "warnings", report

            if attempt >= iterations:
                break

            reporter.log("Найдены замечания, исправляю аннотацию")
            fix_prompt = self.prompts.render(
                "fix",
                original_text=review_source,
                annotation=title,
                issues=report,
                max_chars=self.options.max_annotation_chars,
            )
            try:
                fixed = clean_annotation(
                    self._generate(self.models.review, fix_prompt, reporter)
                )
            except OllamaError as error:
                report = f"{report}\n\nИсправление не выполнено: {error}".strip()
                break
            if fixed:
                title = self._fit_annotation(fixed, reporter)

        note = (
            f"\n\nЗамечания не устранены за {iterations} попыт. "
            "Принят последний вариант — проверьте вручную."
        )
        return title, "warnings", (report + note).strip()

    # ------------------------------------------------------------ служебное

    def _generate(self, model: str, prompt: str, reporter: Reporter) -> str:
        if reporter.cancelled:
            raise Cancelled()
        return self.client.generate(
            model,
            prompt,
            cancel=lambda: reporter.cancelled,
        )

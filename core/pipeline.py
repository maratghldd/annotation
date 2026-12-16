"""Pipeline обработки документа: перевод → аннотация → проверка."""
from __future__ import annotations

import hashlib
import logging
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Dict, List, Optional, Protocol, Tuple

from .errors import Cancelled, OllamaError, PipelineError
from .language import detect_language
from .ollama import ModelSet, OllamaClient
from .processing import DocumentProcessor
from .prompts import PromptStore
from .review import STATUS_FAILED, STATUS_PASSED, STATUS_UNPARSED, parse_review
from .text import (
    annotation_problem,
    clamp_text,
    clean_annotation,
    fit_annotation,
    normalize_text,
    split_chunks,
    strip_trailing_ellipsis,
)

logger = logging.getLogger(__name__)

_LLM_CACHE: Dict[Tuple[str, str], str] = {}
_LLM_CACHE_LOCK = threading.Lock()
_MAX_LLM_CACHE = 256


def clear_llm_cache() -> None:
    with _LLM_CACHE_LOCK:
        _LLM_CACHE.clear()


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
    max_review_iterations: int = 1
    chunk_chars: int = 6000
    max_chunks: int = 12
    direct_annotation_chars: int = 24000
    translate_workers: int = 2
    fast_foreign: bool = False
    cache_dir: Optional[Path] = None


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
    total_chunks: int = 0
    truncated: bool = False
    hierarchical: bool = False
    digests: str = ""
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
            "total_chunks": self.total_chunks,
            "truncated": self.truncated,
            "hierarchical": self.hierarchical,
            "digests": self.digests,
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
        prepared_path: Optional[Path] = None,
        prepared_text: Optional[str] = None,
        prepared_ocr: bool = False,
    ) -> AnalysisResult:
        started = time.monotonic()
        result = AnalysisResult(
            id=uuid.uuid4().hex[:12],
            file_name=source.name,
            original_name=source.name,
            relative_path=str(relative),
        )
        try:
            if prepared_path is not None:
                reporter.log("Текст подготовлен заранее")
                prepared = prepared_path
                self.processor.ocr_used = prepared_ocr
                result.file_name = prepared.name
                result.output_path = str(prepared)
                if self._on_file_created is not None:
                    self._on_file_created(prepared)
                text = (
                    prepared_text
                    if prepared_text is not None
                    else self.processor.extract_text(prepared)
                )
            else:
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

            (
                title,
                review_status,
                review_report,
                chunks,
                total_chunks,
                truncated,
                hierarchical,
                digests,
            ) = self._run_pipeline(text, prepared.name, reporter)
            result.title = title
            result.review_status = review_status
            result.review_report = review_report
            result.chars = len(text)
            result.chunks = chunks
            result.total_chunks = total_chunks
            result.truncated = truncated
            result.hierarchical = hierarchical
            result.digests = digests
            result.ocr_used = self.processor.ocr_used
        except Cancelled:
            raise
        except (PipelineError, OllamaError, OSError) as error:
            result.status = "error"
            result.error = str(error)
            reporter.log(f"Ошибка: {error}")
        except Exception as error:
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
            (
                title,
                review_status,
                review_report,
                chunks,
                total_chunks,
                truncated,
                hierarchical,
                digests,
            ) = self._run_pipeline(text, path.name, reporter)
            result.title = title
            result.review_status = review_status
            result.review_report = review_report
            result.chars = len(text)
            result.chunks = chunks
            result.total_chunks = total_chunks
            result.truncated = truncated
            result.hierarchical = hierarchical
            result.digests = digests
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
            (
                working,
                digests,
                review_source,
                total_chunks,
                truncated,
                hierarchical,
            ) = self._prepare_material(text, path.name, reporter)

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
            title = self._sanitize_title(title) or current_title

            title, status, report = self._review(review_source, title, reporter)
            result.title = title
            result.review_status = status
            result.review_report = report
            result.chars = len(text)
            result.chunks = len(working)
            result.total_chunks = total_chunks
            result.truncated = truncated
            result.hierarchical = hierarchical
            result.digests = digests or ""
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
    ) -> Tuple[str, str, str, int, int, bool, bool, str]:
        try:
            return self._run_pipeline_impl(text, filename, reporter)
        except PipelineError:
            if not self.options.fast_foreign:
                raise
            reporter.log(
                "Быстрый режим не дал результата — повторяю с полным переводом."
            )
            original = self.options
            self.options = replace(original, fast_foreign=False)
            try:
                return self._run_pipeline_impl(text, filename, reporter)
            finally:
                self.options = original

    def _run_pipeline_impl(
        self, text: str, filename: str, reporter: Reporter
    ) -> Tuple[str, str, str, int, int, bool, bool, str]:
        (
            working,
            digest_material,
            review_source,
            total_chunks,
            truncated,
            hierarchical,
        ) = self._prepare_material(text, filename, reporter)
        reporter.progress(0.55)
        title = self._annotate(working, digest_material, filename, reporter)
        reporter.progress(0.8)
        title, review_status, review_report = self._review(
            review_source, title, reporter
        )
        reporter.progress(0.95)
        return (
            title,
            review_status,
            review_report,
            len(working),
            total_chunks,
            truncated,
            hierarchical,
            digest_material or "",
        )

    def _prepare_material(
        self, text: str, filename: str, reporter: Reporter
    ) -> Tuple[List[str], Optional[str], str, int, bool, bool]:
        text = normalize_text(text)
        if not text:
            raise PipelineError("В документе не найден текст.")

        chunks, _ = split_chunks(text, self.options.chunk_chars, max_chunks=0)
        if not chunks:
            raise PipelineError("В документе не найден текст.")
        total_chunks = len(chunks)
        chunks_per_group = max(1, self.options.max_chunks)
        truncated = False

        working = chunks
        if self.options.enable_translation:
            language = detect_language(text)
            if language == "ru":
                reporter.log("Текст уже на русском — перевод пропущен.")
            elif self.options.fast_foreign:
                reporter.log(
                    "Быстрый режим: перевод пропущен, конспект сразу по оригиналу."
                )
            else:
                reporter.log("Текст не на русском — перевожу.")
                working = self._translate(chunks, filename, reporter)
                reporter.log(f"Перевод готов: {len(working)} фрагм.")

        digest_material: Optional[str] = None
        review_source = "\n\n".join(working)
        hierarchical = False
        direct_limit = max(200, self.options.direct_annotation_chars)

        if len(working) > 1:
            joined = "\n\n".join(working)
            if len(joined) <= direct_limit:
                reporter.log("Документ помещается в контекст — аннотация без конспектов.")
            else:
                hierarchical = True
                groups = self._group_chunks_by_chars(working, direct_limit)
                reporter.log(
                    f"Групповая обработка: {len(working)} фрагментов "
                    f"в {len(groups)} групп."
                )
                summaries = self._summarize_groups(groups, reporter)
                level = 1
                while (
                    len(summaries) > 1
                    and sum(len(summary) for summary in summaries) > direct_limit
                ):
                    next_summaries = self._build_group_summaries(
                        summaries, chunks_per_group, reporter
                    )
                    if len(next_summaries) >= len(summaries):
                        break
                    summaries = next_summaries
                    level += 1
                    reporter.log(
                        f"Иерархическая сводка, уровень {level}: "
                        f"{len(summaries)} групп."
                    )
                digest_material = "\n\n".join(summaries)
                review_source = digest_material

        review_budget = max(8000, min(60000, self.options.chunk_chars * 10))
        if len(review_source) > review_budget:
            review_source = clamp_text(review_source, review_budget)
            reporter.log(
                "Материал проверки сокращён до лимита; проверьте большие разделы вручную."
            )
        return (
            working,
            digest_material,
            review_source,
            total_chunks,
            truncated,
            hierarchical,
        )

    def _translate(
        self, chunks: List[str], filename: str, reporter: Reporter
    ) -> List[str]:
        total = len(chunks)

        def translate_one(item):
            index, chunk = item
            reporter.log(f"Перевод фрагмента {index} из {total}")
            prompt = self.prompts.render(
                "translate",
                filename=filename,
                part=index,
                parts=total,
                text=chunk,
            )
            try:
                result = self._cached_generate(
                    self.models.translate, prompt, reporter
                )
            except OllamaError as error:
                reporter.log(
                    f"Перевод фрагмента {index} не удался ({error}); использую оригинал."
                )
                result = chunk
            reporter.progress(0.08 + 0.32 * index / total)
            return result or chunk

        workers = max(1, min(total, int(self.options.translate_workers)))
        if workers <= 1:
            return [translate_one(item) for item in enumerate(chunks, start=1)]

        with ThreadPoolExecutor(max_workers=workers) as executor:
            return list(executor.map(translate_one, enumerate(chunks, start=1)))

    def _build_digest_list(self, chunks: List[str], reporter: Reporter) -> List[str]:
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
        reporter.log("Конспекты готовы")
        return digests

    def _group_chunks_by_chars(
        self, chunks: List[str], budget_chars: int
    ) -> List[List[str]]:
        groups: List[List[str]] = []
        current: List[str] = []
        used = 0
        for chunk in chunks:
            size = len(chunk) + (2 if current else 0)
            if current and used + size > budget_chars:
                groups.append(current)
                current = []
                used = 0
                size = len(chunk)
            current.append(chunk)
            used += size
        if current:
            groups.append(current)
        return groups

    def _build_group_summaries(
        self, digests: List[str], group_size: int, reporter: Reporter
    ) -> List[str]:
        groups = [
            digests[index : index + group_size]
            for index in range(0, len(digests), group_size)
        ]
        return self._summarize_groups(groups, reporter)

    def _summarize_groups(
        self, groups: List[List[str]], reporter: Reporter
    ) -> List[str]:
        limit = min(600, max(300, self.options.max_annotation_chars))
        summaries: List[str] = []
        for index, group in enumerate(groups, start=1):
            text = "\n\n".join(group)
            prompt = self.prompts.render(
                "digest",
                part=index,
                parts=len(groups),
                max_chars=limit,
                text=text,
            )
            try:
                summary = clean_annotation(
                    self._cached_generate(self.models.annotate, prompt, reporter)
                )
            except OllamaError as error:
                reporter.log(f"Групповой конспект {index} не удался: {error}")
                summary = ""
            if not summary:
                summary = clamp_text(text, limit)
            summaries.append(f"Группа {index}:\n{summary}")
            reporter.progress(0.55 + 0.1 * index / len(groups))
        return summaries

    def _annotate(
        self,
        working: List[str],
        digest_material: Optional[str],
        filename: str,
        reporter: Reporter,
    ) -> str:
        material = digest_material or "\n\n".join(working)
        reporter.log("Создание аннотации")
        prompt = self.prompts.render(
            "annotate",
            filename=filename,
            max_chars=self.options.max_annotation_chars,
            text=material,
            repair_note="",
        )
        raw = self._generate(self.models.annotate, prompt, reporter)
        annotation = clean_annotation(raw)
        problem = annotation_problem(raw) or annotation_problem(annotation)
        fallback = annotation

        if problem:
            reporter.log(f"Аннотация требует исправления: {problem}.")
            repair_prompt = self.prompts.render(
                "annotate",
                filename=filename,
                max_chars=self.options.max_annotation_chars,
                text=material,
                repair_note=(
                    "Предыдущий ответ был отклонён: "
                    f"{problem}. Верни законченный текст без квадратных скобок "
                    "и без многоточия в конце. Не добавляй пояснений."
                ),
            )
            try:
                raw = self._generate(self.models.annotate, repair_prompt, reporter)
                annotation = clean_annotation(raw) or fallback
            except OllamaError as error:
                reporter.log(f"Повторная аннотация не удалась: {error}")
                annotation = fallback

        if not annotation:
            raise PipelineError("Модель аннотирования вернула пустой ответ.")
        annotation = self._fit_annotation(annotation, reporter)
        annotation = strip_trailing_ellipsis(annotation)
        if not annotation:
            raise PipelineError("Модель аннотирования вернула пустой ответ.")
        remaining_problem = annotation_problem(annotation)
        if remaining_problem:
            reporter.log(
                f"Аннотация сохранена после очистки, замечание: {remaining_problem}."
            )
        return annotation

    def _fit_annotation(self, annotation: str, reporter: Reporter) -> str:
        limit = self.options.max_annotation_chars
        if len(annotation) > limit:
            reporter.log(
                f"Аннотация длиннее лимита ({len(annotation)} > {limit}), "
                "обрезаю по границе предложения."
            )
            return fit_annotation(annotation, limit)
        return annotation

    def _sanitize_title(self, text: str) -> str:
        cleaned = clean_annotation(text)
        if not cleaned:
            return ""
        cleaned = fit_annotation(cleaned, self.options.max_annotation_chars)
        return strip_trailing_ellipsis(cleaned)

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
                candidate = self._sanitize_title(outcome.annotation)
                if candidate:
                    title = candidate
            report = outcome.report

            if outcome.status == STATUS_PASSED:
                return self._sanitize_title(title) or title, "passed", report
            if outcome.status == STATUS_UNPARSED:
                return self._sanitize_title(title) or title, "warnings", report
            if outcome.status != STATUS_FAILED:
                return self._sanitize_title(title) or title, "warnings", report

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
                title = self._sanitize_title(fixed) or title

        note = (
            f"\n\nЗамечания не устранены за {iterations} попыт. "
            "Принят последний вариант — проверьте вручную."
        )
        return self._sanitize_title(title) or title, "warnings", (report + note).strip()

    # ------------------------------------------------------------ служебное

    def _generate(self, model: str, prompt: str, reporter: Reporter) -> str:
        if reporter.cancelled:
            raise Cancelled()
        return self.client.generate(
            model,
            prompt,
            cancel=lambda: reporter.cancelled,
        )

    def _cached_generate(self, model: str, prompt: str, reporter: Reporter) -> str:
        key_hex = hashlib.sha256(
            (model + "\0" + prompt).encode("utf-8")
        ).hexdigest()
        key = (model, key_hex)
        with _LLM_CACHE_LOCK:
            cached = _LLM_CACHE.get(key)
        if cached is not None:
            return cached

        cache_path = None
        if self.options.cache_dir is not None:
            cache_path = Path(self.options.cache_dir) / f"{key_hex}.txt"
            try:
                if cache_path.exists():
                    cached = cache_path.read_text(encoding="utf-8")
                    with _LLM_CACHE_LOCK:
                        _LLM_CACHE[key] = cached
                    return cached
            except OSError as error:
                logger.warning("Не удалось прочитать кеш %s: %s", cache_path, error)

        result = self._generate(model, prompt, reporter)
        with _LLM_CACHE_LOCK:
            _LLM_CACHE[key] = result
            while len(_LLM_CACHE) > _MAX_LLM_CACHE:
                _LLM_CACHE.pop(next(iter(_LLM_CACHE)))
        if cache_path is not None:
            try:
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                temporary = cache_path.with_name(
                    f"{cache_path.stem}.{threading.get_ident()}.tmp"
                )
                temporary.write_text(result, encoding="utf-8")
                temporary.replace(cache_path)
            except OSError as error:
                logger.warning("Не удалось записать кеш %s: %s", cache_path, error)
        return result

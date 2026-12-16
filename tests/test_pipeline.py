"""Тесты pipeline на фейковом клиенте Ollama."""
import pytest
from docx import Document

from config import settings
from core.errors import Cancelled, OllamaError
from core.ollama import ModelSet
from core.pipeline import DocumentAnalyzer, PipelineOptions, clear_llm_cache
from core.processing import DocumentProcessor
from core.prompts import PromptStore


class DummyReporter:
    def __init__(self):
        self.logs = []
        self.progress_values = []
        self._cancelled = False

    @property
    def cancelled(self):
        return self._cancelled

    def log(self, message):
        self.logs.append(message)

    def progress(self, value):
        self.progress_values.append(value)


ANNOTATION = "Тестовая аннотация документа о поставке оборудования по договору."


class FakeClient:
    def __init__(
        self,
        review_outcomes=("PASS",),
        fail_translate=False,
        empty_annotation=False,
        annotation_sequence=None,
    ):
        self.review_outcomes = list(review_outcomes)
        self.fail_translate = fail_translate
        self.empty_annotation = empty_annotation
        self.annotation_sequence = list(annotation_sequence or [])
        self.calls = []

    @staticmethod
    def classify(prompt):
        if "Исправь аннотацию" in prompt:
            return "fix"
        if "===СТАТУС===" in prompt:
            return "review"
        if "Составь конспект фрагмента" in prompt:
            return "digest"
        if "Переведи фрагмент документа" in prompt:
            return "translate"
        if "Составь аннотацию документа" in prompt:
            return "annotate"
        raise AssertionError("Неизвестный промпт: " + prompt[:120])

    def generate(self, model, prompt, cancel=None, temperature=0.2):
        kind = self.classify(prompt)
        self.calls.append((model, kind))
        if cancel is not None and cancel():
            raise Cancelled()

        if kind == "translate":
            if self.fail_translate:
                raise OllamaError("модель перевода недоступна")
            return "Переведённый текст фрагмента."
        if kind == "digest":
            return "Ключевой факт фрагмента."
        if kind == "annotate":
            if self.annotation_sequence:
                return self.annotation_sequence.pop(0)
            return "" if self.empty_annotation else ANNOTATION
        if kind == "fix":
            return "Исправленная аннотация документа."
        if kind == "review":
            outcome = self.review_outcomes.pop(0) if len(self.review_outcomes) > 1 else self.review_outcomes[0]
            if outcome == "BAD_FORMAT":
                return "Совсем не тот формат ответа."
            status = "PASS" if outcome == "PASS" else "FAIL"
            report = "Замечаний нет" if status == "PASS" else "Есть вымышленный факт"
            return (
                f"===СТАТУС===\n{status}\n"
                f"===ОТЧЁТ===\n{report}\n"
                "===ПЕРЕСКАЗ===\nУточнённая аннотация документа.\n"
                "===КОНЕЦ==="
            )
        raise AssertionError(kind)


@pytest.fixture()
def analyzer_factory(tmp_path):
    prompts = PromptStore(settings.prompts_dir, tmp_path / "prompts")
    processor = DocumentProcessor()

    def build(client, on_file_created=None, **option_overrides):
        options = PipelineOptions(
            enable_translation=option_overrides.get("enable_translation", False),
            enable_review=option_overrides.get("enable_review", False),
            max_annotation_chars=option_overrides.get("max_annotation_chars", 800),
            max_review_iterations=option_overrides.get("max_review_iterations", 2),
            chunk_chars=option_overrides.get("chunk_chars", 6000),
            max_chunks=option_overrides.get("max_chunks", 12),
            direct_annotation_chars=option_overrides.get("direct_annotation_chars", 24000),
            translate_workers=option_overrides.get("translate_workers", 2),
            fast_foreign=option_overrides.get("fast_foreign", False),
            cache_dir=option_overrides.get("cache_dir"),
        )
        return DocumentAnalyzer(
            client=client,
            prompts=prompts,
            models=ModelSet("translate-m", "annotate-m", "review-m"),
            options=options,
            processor=processor,
            on_file_created=on_file_created,
        )

    return build


def make_docx(path, paragraphs):
    path.parent.mkdir(parents=True, exist_ok=True)
    document = Document()
    for text in paragraphs:
        document.add_paragraph(text)
    document.save(str(path))
    return path


def test_short_document_annotation(analyzer_factory, tmp_path):
    source = make_docx(tmp_path / "src" / "doc.docx", ["Договор поставки оборудования."])
    client = FakeClient()
    analyzer = analyzer_factory(client)
    reporter = DummyReporter()

    result = analyzer.analyze(source, tmp_path / "out", source.name, reporter)

    assert result.status == "success"
    assert result.title == ANNOTATION
    assert result.review_status == "skipped"
    assert result.chunks == 1
    assert [kind for _, kind in client.calls] == ["annotate"]
    assert result.output_path.endswith("doc.docx")


def test_annotation_is_clamped_to_limit(analyzer_factory, tmp_path):
    source = make_docx(tmp_path / "doc.docx", ["Текст документа."])
    analyzer = analyzer_factory(FakeClient(), max_annotation_chars=40)
    result = analyzer.analyze(source, tmp_path / "out", source.name, DummyReporter())

    assert result.status == "success"
    assert len(result.title) <= 40
    assert not result.title.endswith("…")


def test_long_document_uses_digests(analyzer_factory, tmp_path):
    paragraphs = [
        f"Розділ {index}. " + "Деталі договору щодо поставки обладнання. " * 12
        for index in range(6)
    ]
    source = make_docx(tmp_path / "doc.docx", paragraphs)
    client = FakeClient()
    analyzer = analyzer_factory(
        client,
        enable_translation=True,
        enable_review=True,
        chunk_chars=400,
        max_chunks=3,
        direct_annotation_chars=200,
    )
    reporter = DummyReporter()

    result = analyzer.analyze(source, tmp_path / "out", source.name, reporter)

    assert result.status == "success"
    kinds = [kind for _, kind in client.calls]
    assert kinds.count("translate") == 12
    assert kinds.count("digest") == 2
    assert kinds.count("annotate") == 1
    assert result.chunks == 12
    assert result.total_chunks == 12
    assert result.hierarchical is True
    assert any("Групповая обработка" in message for message in reporter.logs)


def test_small_document_skips_digests(analyzer_factory, tmp_path):
    paragraphs = [
        f"Розділ {index}. " + "Деталі договору щодо поставки обладнання. " * 4
        for index in range(3)
    ]
    source = make_docx(tmp_path / "doc.docx", paragraphs)
    client = FakeClient()
    analyzer = analyzer_factory(client, chunk_chars=200, max_chunks=12)

    result = analyzer.analyze(source, tmp_path / "out", source.name, DummyReporter())

    assert result.status == "success"
    assert result.hierarchical is False
    assert result.total_chunks > 1
    kinds = [kind for _, kind in client.calls]
    assert kinds == ["annotate"]


def test_intermediate_results_are_cached(analyzer_factory, tmp_path):
    source = make_docx(
        tmp_path / "doc.docx",
        ["Розділ 1. " + "Деталі договору щодо поставки обладнання. " * 60],
    )
    client = FakeClient()
    analyzer = analyzer_factory(
        client,
        enable_translation=True,
        chunk_chars=200,
        direct_annotation_chars=200,
    )

    analyzer.analyze(source, tmp_path / "out1", source.name, DummyReporter())
    first_calls = list(client.calls)
    assert sum(1 for _, kind in first_calls if kind == "digest") >= 1

    analyzer.analyze(source, tmp_path / "out2", source.name, DummyReporter())
    second_calls = client.calls[len(first_calls) :]
    assert [kind for _, kind in second_calls] == ["annotate"]


def test_fast_foreign_skips_translation(analyzer_factory, tmp_path):
    source = make_docx(
        tmp_path / "doc.docx",
        ["Документ містить текст про поставку обладнання. " * 10],
    )
    client = FakeClient()
    analyzer = analyzer_factory(
        client,
        enable_translation=True,
        fast_foreign=True,
        chunk_chars=200,
        direct_annotation_chars=200,
    )
    reporter = DummyReporter()

    result = analyzer.analyze(source, tmp_path / "out", source.name, reporter)

    assert result.status == "success"
    assert "translate" not in [kind for _, kind in client.calls]
    assert any("Быстрый режим" in message for message in reporter.logs)


def test_intermediate_results_persist_on_disk(analyzer_factory, tmp_path):
    source = make_docx(
        tmp_path / "doc.docx",
        ["Розділ 1. " + "Деталі договору щодо поставки обладнання. " * 60],
    )
    client = FakeClient()
    options = {
        "enable_translation": True,
        "chunk_chars": 200,
        "direct_annotation_chars": 200,
        "cache_dir": tmp_path / "cache",
    }
    analyzer_factory(client, **options).analyze(
        source, tmp_path / "out1", source.name, DummyReporter()
    )
    first_count = len(client.calls)
    clear_llm_cache()

    analyzer_factory(client, **options).analyze(
        source, tmp_path / "out2", source.name, DummyReporter()
    )
    second_calls = client.calls[first_count:]
    assert [kind for _, kind in second_calls] == ["annotate"]


def test_review_fail_then_pass(analyzer_factory, tmp_path):
    source = make_docx(tmp_path / "doc.docx", ["Текст документа."])
    client = FakeClient(review_outcomes=("FAIL", "PASS"))
    analyzer = analyzer_factory(client, enable_review=True, max_review_iterations=2)

    result = analyzer.analyze(source, tmp_path / "out", source.name, DummyReporter())

    kinds = [kind for _, kind in client.calls]
    assert result.status == "success"
    assert result.review_status == "passed"
    assert "fix" in kinds
    assert kinds.count("review") == 2


def test_review_always_fail_gives_warnings(analyzer_factory, tmp_path):
    source = make_docx(tmp_path / "doc.docx", ["Текст документа."])
    client = FakeClient(review_outcomes=("FAIL", "FAIL"))
    analyzer = analyzer_factory(client, enable_review=True, max_review_iterations=2)

    result = analyzer.analyze(source, tmp_path / "out", source.name, DummyReporter())

    assert result.status == "success"
    assert result.review_status == "warnings"
    assert "не устранены" in result.review_report
    assert [kind for _, kind in client.calls].count("fix") == 1


def test_review_bad_format_gives_warnings(analyzer_factory, tmp_path):
    source = make_docx(tmp_path / "doc.docx", ["Текст документа."])
    client = FakeClient(review_outcomes=("BAD_FORMAT",))
    analyzer = analyzer_factory(client, enable_review=True)

    result = analyzer.analyze(source, tmp_path / "out", source.name, DummyReporter())

    assert result.status == "success"
    assert result.review_status == "warnings"
    assert "не удалось разобрать" in result.review_report.lower()


def test_translation_failure_falls_back_to_original(analyzer_factory, tmp_path):
    source = make_docx(tmp_path / "doc.docx", ["Документ містить текст про поставку."])
    client = FakeClient(fail_translate=True)
    analyzer = analyzer_factory(client, enable_translation=True)
    reporter = DummyReporter()

    result = analyzer.analyze(source, tmp_path / "out", source.name, reporter)

    assert result.status == "success"
    assert any("использую оригинал" in message for message in reporter.logs)


def test_russian_text_skips_translation(analyzer_factory, tmp_path):
    text = (
        "Документ содержит методические рекомендации по защите терминалов "
        "спутниковой связи. Необходимо учитывать влияние радиоэлектронной борьбы "
        "на скорость передачи данных и обеспечивать работоспособность оборудования."
    )
    source = make_docx(tmp_path / "doc.docx", [text])
    client = FakeClient()
    analyzer = analyzer_factory(client, enable_translation=True)
    reporter = DummyReporter()

    result = analyzer.analyze(source, tmp_path / "out", source.name, reporter)

    assert result.status == "success"
    assert "translate" not in [kind for _, kind in client.calls]
    assert any("перевод пропущен" in message.lower() for message in reporter.logs)


def test_empty_annotation_is_error(analyzer_factory, tmp_path):
    source = make_docx(tmp_path / "doc.docx", ["Текст документа."])
    analyzer = analyzer_factory(FakeClient(empty_annotation=True))

    result = analyzer.analyze(source, tmp_path / "out", source.name, DummyReporter())

    assert result.status == "error"
    assert "пустой ответ" in (result.error or "")


def test_annotation_with_placeholder_is_repaired(analyzer_factory, tmp_path):
    source = make_docx(tmp_path / "doc.docx", ["Текст документа."])
    client = FakeClient(
        annotation_sequence=["[Аннотация документа — вставить текст]", ANNOTATION]
    )
    analyzer = analyzer_factory(client)
    reporter = DummyReporter()

    result = analyzer.analyze(source, tmp_path / "out", source.name, reporter)

    assert result.status == "success"
    assert result.title == ANNOTATION
    kinds = [kind for _, kind in client.calls]
    assert kinds.count("annotate") == 2
    assert any("требует исправления" in message for message in reporter.logs)


def test_annotation_with_trailing_ellipsis_is_repaired(analyzer_factory, tmp_path):
    source = make_docx(tmp_path / "doc.docx", ["Текст документа."])
    client = FakeClient(annotation_sequence=["Текст документа…", ANNOTATION])
    analyzer = analyzer_factory(client)
    reporter = DummyReporter()

    result = analyzer.analyze(source, tmp_path / "out", source.name, reporter)

    assert result.status == "success"
    assert result.title == ANNOTATION
    assert kinds_count(client, "annotate") == 2
    assert any("требует исправления" in message for message in reporter.logs)


def kinds_count(client, kind):
    return sum(1 for _, item in client.calls if item == kind)


def test_empty_document_is_error(analyzer_factory, tmp_path):
    source = make_docx(tmp_path / "doc.docx", [])
    analyzer = analyzer_factory(FakeClient())

    result = analyzer.analyze(source, tmp_path / "out", source.name, DummyReporter())

    assert result.status == "error"
    assert "не найден текст" in (result.error or "")


def test_cancelled_reporter_stops_analysis(analyzer_factory, tmp_path):
    source = make_docx(tmp_path / "doc.docx", ["Текст документа."])
    analyzer = analyzer_factory(FakeClient())
    reporter = DummyReporter()
    reporter._cancelled = True

    with pytest.raises(Cancelled):
        analyzer.analyze(source, tmp_path / "out", source.name, reporter)


def test_analyze_existing_reuses_docx(analyzer_factory, tmp_path):
    path = make_docx(tmp_path / "out" / "doc.docx", ["Текст документа."])
    analyzer = analyzer_factory(FakeClient())

    result = analyzer.analyze_existing(path, DummyReporter())

    assert result.status == "success"
    assert result.title == ANNOTATION
    assert result.output_path == str(path)


def test_created_file_callback_invoked_before_processing(analyzer_factory, tmp_path):
    source = make_docx(tmp_path / "doc.docx", ["Текст документа."])
    created = []
    analyzer = analyzer_factory(FakeClient(), on_file_created=created.append)

    result = analyzer.analyze(source, tmp_path / "out", source.name, DummyReporter())

    assert result.status == "success"
    assert created == [tmp_path / "out" / "doc.docx"]
    assert created[0].exists()

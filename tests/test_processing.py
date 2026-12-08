"""Тесты подготовки документов."""
import shutil
import subprocess
from pathlib import Path

import pytest
from docx import Document

from core.errors import Cancelled, PipelineError
from core.processing import SUPPORTED_EXTENSIONS, DocumentProcessor, find_tesseract

TESSERACT_AVAILABLE = find_tesseract() is not None
CYRILLIC_FONT = Path(r"C:\Windows\Fonts\arial.ttf")


def make_docx(path, paragraphs, table=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    document = Document()
    for text in paragraphs:
        document.add_paragraph(text)
    if table:
        rows = len(table)
        columns = len(table[0])
        doc_table = document.add_table(rows=rows, cols=columns)
        for row_index, row in enumerate(table):
            for column_index, value in enumerate(row):
                doc_table.cell(row_index, column_index).text = value
    document.save(str(path))
    return path


def test_find_files_recursive_and_filtered(tmp_path):
    make_docx(tmp_path / "a.docx", ["Текст"])
    make_docx(tmp_path / "nested" / "b.docx", ["Текст"])
    (tmp_path / "notes.txt").write_text("не документ", encoding="utf-8")
    (tmp_path / "~$temp.docx").write_text("временный", encoding="utf-8")
    make_docx(tmp_path / ".hidden" / "secret.docx", ["Текст"])

    files = DocumentProcessor.find_files(tmp_path)
    names = [path.name for path in files]
    assert names == ["a.docx", "b.docx"]


def test_find_files_limit(tmp_path):
    for index in range(3):
        make_docx(tmp_path / f"doc{index}.docx", ["Текст"])
    files = DocumentProcessor.find_files(tmp_path, limit=2)
    assert len(files) == 2


def test_find_files_cancel(tmp_path):
    make_docx(tmp_path / "doc.docx", ["Текст"])
    with pytest.raises(Cancelled):
        DocumentProcessor.find_files(tmp_path, cancel=lambda: True)


def test_prepare_mirrors_folder_structure(tmp_path):
    source = make_docx(tmp_path / "src" / "2024" / "doc.docx", ["Текст"])
    output = tmp_path / "out"

    processor = DocumentProcessor()
    prepared = processor.prepare(source, output, source.relative_to(tmp_path / "src"))

    assert prepared == output / "2024" / "doc.docx"
    assert prepared.exists()


def test_extract_text_includes_paragraphs_and_tables(tmp_path):
    path = make_docx(
        tmp_path / "doc.docx",
        ["Договор поставки", "", "Стороны согласовали условия."],
        table=[["Позиция", "Сумма"], ["Стол", "100"]],
    )
    processor = DocumentProcessor()
    text = processor.extract_text(path)

    assert "Договор поставки" in text
    assert "Позиция | Сумма" in text
    assert "Стол | 100" in text


def test_pdf_with_text_layer_converted(tmp_path):
    fitz = pytest.importorskip("fitz")
    pdf_path = tmp_path / "src" / "scan.pdf"
    pdf_path.parent.mkdir(parents=True, exist_ok=True)

    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 72), "Dogovor postavki oborudovaniya")
    document.save(str(pdf_path))
    document.close()

    processor = DocumentProcessor()
    prepared = processor.prepare(pdf_path, tmp_path / "out", pdf_path.name)
    text = processor.extract_text(prepared)

    assert prepared.suffix == ".docx"
    assert "Dogovor postavki" in text


def test_pdf_without_text_raises(tmp_path):
    fitz = pytest.importorskip("fitz")
    pdf_path = tmp_path / "empty.pdf"
    document = fitz.open()
    document.new_page()
    document.save(str(pdf_path))
    document.close()

    processor = DocumentProcessor()
    with pytest.raises(PipelineError) as error:
        processor.prepare(pdf_path, tmp_path / "out", pdf_path.name)
    assert "OCR" in str(error.value)


def test_pdf_without_text_uses_ocr_when_available(tmp_path, monkeypatch):
    fitz = pytest.importorskip("fitz")
    pdf_path = tmp_path / "scan.pdf"
    document = fitz.open()
    document.new_page()
    document.save(str(pdf_path))
    document.close()

    processor = DocumentProcessor()
    monkeypatch.setattr(
        processor, "_ocr_page", lambda page, number: "Распознанный текст скана."
    )
    prepared = processor.prepare(pdf_path, tmp_path / "out", pdf_path.name)

    assert "Распознанный текст" in processor.extract_text(prepared)


def test_docx_text_from_header_when_body_is_empty(tmp_path):
    path = tmp_path / "header-only.docx"
    document = Document()
    section = document.sections[0]
    section.header.paragraphs[0].text = "Шапка документа"
    document.add_paragraph("")
    document.save(str(path))

    processor = DocumentProcessor()
    assert "Шапка документа" in processor.extract_text(path)


def test_extract_text_is_cached(tmp_path, monkeypatch):
    path = make_docx(tmp_path / "cached.docx", ["Текст для кеша."])
    processor = DocumentProcessor()
    calls = []
    original = processor._extract_text_uncached

    def counted(docx_path):
        calls.append(docx_path)
        return original(docx_path)

    monkeypatch.setattr(processor, "_extract_text_uncached", counted)

    assert "Текст для кеша" in processor.extract_text(path)
    assert "Текст для кеша" in processor.extract_text(path)
    assert len(calls) == 1


def test_doc_without_libreoffice_raises(tmp_path):
    doc_path = tmp_path / "old.doc"
    doc_path.write_bytes(b"fake")
    processor = DocumentProcessor()
    processor.libreoffice_path = None
    with pytest.raises(PipelineError) as error:
        processor.prepare(doc_path, tmp_path / "out", doc_path.name)
    assert "LibreOffice" in str(error.value)


def test_doc_conversion_uses_isolated_profile(tmp_path, monkeypatch):
    doc_path = tmp_path / "old.doc"
    doc_path.write_bytes(b"fake")
    output = tmp_path / "out"
    output.mkdir()
    expected = output / "old.docx"

    calls = {}

    def fake_run(args, **kwargs):
        calls["args"] = args
        expected.write_bytes(b"PK")
        return subprocess.CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr("core.processing.subprocess.run", fake_run)

    processor = DocumentProcessor()
    processor.libreoffice_path = "soffice"
    prepared = processor.prepare(doc_path, output, doc_path.name)

    assert prepared == expected
    assert any(str(arg).startswith("-env:UserInstallation=file:") for arg in calls["args"])


def _make_scan_image(path: Path) -> Path:
    pytest.importorskip("pytesseract")
    from PIL import Image, ImageDraw, ImageFont

    if not CYRILLIC_FONT.exists():
        pytest.skip("нет шрифта с кириллицей")
    font = ImageFont.truetype(str(CYRILLIC_FONT), 44)
    image = Image.new("RGB", (1400, 320), "white")
    draw = ImageDraw.Draw(image)
    draw.text((50, 40), "Договор поставки оборудования", font=font, fill="black")
    draw.text((50, 120), "Срок поставки 30 дней, сумма 1000000 рублей", font=font, fill="black")
    draw.text((50, 200), "Гарантия 24 месяца", font=font, fill="black")
    image.save(path)
    return path


@pytest.mark.skipif(not TESSERACT_AVAILABLE, reason="Tesseract не установлен")
def test_ocr_docx_with_image_only(tmp_path):
    image_path = _make_scan_image(tmp_path / "scan.png")
    docx_path = tmp_path / "scan.docx"
    document = Document()
    document.add_picture(str(image_path))
    document.save(str(docx_path))

    processor = DocumentProcessor()
    prepared = processor.prepare(docx_path, tmp_path / "out", docx_path.name)
    text = processor.extract_text(prepared)

    assert "Договор" in text
    assert processor.ocr_used is True


@pytest.mark.skipif(not TESSERACT_AVAILABLE, reason="Tesseract не установлен")
def test_ocr_scanned_pdf(tmp_path):
    fitz = pytest.importorskip("fitz")
    image_path = _make_scan_image(tmp_path / "scan.png")
    pdf_path = tmp_path / "scan.pdf"
    pdf = fitz.open()
    page = pdf.new_page(width=1400, height=320)
    page.insert_image(fitz.Rect(0, 0, 1400, 320), filename=str(image_path))
    pdf.save(str(pdf_path))
    pdf.close()

    processor = DocumentProcessor()
    prepared = processor.prepare(pdf_path, tmp_path / "out", pdf_path.name)
    text = processor.extract_text(prepared)

    assert "Договор" in text
    assert processor.ocr_used is True


@pytest.mark.skipif(not TESSERACT_AVAILABLE, reason="Tesseract не установлен")
def test_image_disguised_as_docx(tmp_path):
    image_path = _make_scan_image(tmp_path / "scan.png")
    fake_docx = tmp_path / "fake.docx"
    shutil.copy2(image_path, fake_docx)

    processor = DocumentProcessor()
    prepared = processor.prepare(fake_docx, tmp_path / "out", fake_docx.name)
    text = processor.extract_text(prepared)

    assert prepared.suffix == ".docx"
    assert "Договор" in text
    assert processor.ocr_used is True


def test_supported_extensions_are_expected():
    assert set(SUPPORTED_EXTENSIONS) == {".docx", ".doc", ".pdf"}

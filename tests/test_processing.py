"""Тесты подготовки документов."""
import subprocess

import pytest
from docx import Document

from core.errors import PipelineError
from core.processing import SUPPORTED_EXTENSIONS, DocumentProcessor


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


def test_supported_extensions_are_expected():
    assert set(SUPPORTED_EXTENSIONS) == {".docx", ".doc", ".pdf"}

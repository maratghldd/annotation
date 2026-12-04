"""Чтение и подготовка документов: .docx, .doc, .pdf."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Callable, Iterator, List, Optional, Union

from docx import Document
from docx.document import Document as DocxDocument
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph

from .errors import PipelineError
from .text import normalize_text

SUPPORTED_EXTENSIONS = (".docx", ".doc", ".pdf")

_LIBREOFFICE_CANDIDATES = (
    r"C:\Program Files\LibreOffice\program\soffice.exe",
    r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
    "/Applications/LibreOffice.app/Contents/MacOS/soffice",
    "/usr/bin/soffice",
    "/usr/local/bin/soffice",
    "/usr/lib/libreoffice/program/soffice",
)


def find_libreoffice() -> Optional[str]:
    """Ищет исполняемый файл LibreOffice."""
    for candidate in _LIBREOFFICE_CANDIDATES:
        if Path(candidate).exists():
            return candidate
    found = shutil.which("soffice") or shutil.which("libreoffice")
    return found


def _iter_blocks(document: DocxDocument) -> Iterator[Union[Paragraph, Table]]:
    """Идёт по телу документа в исходном порядке: абзацы и таблицы."""
    body = document.element.body
    for child in body.iterchildren():
        if child.tag == qn("w:p"):
            yield Paragraph(child, document)
        elif child.tag == qn("w:tbl"):
            yield Table(child, document)


class DocumentProcessor:
    def __init__(
        self,
        log: Optional[Callable[[str], None]] = None,
        max_pdf_pages: int = 50,
    ) -> None:
        self._log = log or (lambda message: None)
        self.max_pdf_pages = max_pdf_pages
        self.libreoffice_path = find_libreoffice()

    # ------------------------------------------------------------ Поиск файлов

    @staticmethod
    def find_files(root: Path) -> List[Path]:
        """Все поддерживаемые документы в папке, включая вложенные."""
        files: List[Path] = []
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            if any(part.startswith(".") for part in path.relative_to(root).parts):
                continue
            if path.name.startswith("~$"):
                continue
            if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
                continue
            files.append(path)
        files.sort(key=lambda item: str(item.relative_to(root)).casefold())
        return files

    # ------------------------------------------------------------ Подготовка

    def prepare(self, source: Path, target_root: Path, relative: Path) -> Path:
        """Копирует/конвертирует документ в target_root, сохраняя структуру папок."""
        relative = Path(relative)
        destination_dir = target_root / relative.parent
        destination_dir.mkdir(parents=True, exist_ok=True)
        destination = destination_dir / (relative.stem + ".docx")

        if source.resolve() == destination.resolve():
            return source

        suffix = source.suffix.lower()
        if suffix == ".docx":
            shutil.copy2(source, destination)
            return destination
        if suffix == ".doc":
            return self._convert_doc(source, destination)
        if suffix == ".pdf":
            return self._convert_pdf(source, destination)
        raise PipelineError(f"Формат {suffix or 'без расширения'} не поддерживается.")

    def _convert_doc(self, source: Path, destination: Path) -> Path:
        if not self.libreoffice_path:
            raise PipelineError(
                "Для .doc нужен LibreOffice, но он не найден. "
                "Установите LibreOffice или сохраните документ как .docx."
            )
        # Отдельный профиль LibreOffice: не конфликтует с уже открытым офисом.
        profile_dir = Path(tempfile.mkdtemp(prefix="annotator-lo-"))
        try:
            completed = subprocess.run(
                [
                    self.libreoffice_path,
                    "--headless",
                    f"-env:UserInstallation={profile_dir.as_uri()}",
                    "--convert-to",
                    "docx",
                    "--outdir",
                    str(destination.parent),
                    str(source),
                ],
                check=False,
                capture_output=True,
                timeout=180,
            )
        except subprocess.TimeoutExpired as error:
            raise PipelineError("LibreOffice не успел сконвертировать .doc за 3 минуты.") from error
        except OSError as error:
            raise PipelineError(f"Не удалось запустить LibreOffice: {error}") from error
        finally:
            shutil.rmtree(profile_dir, ignore_errors=True)

        if not destination.exists():
            detail = (completed.stderr or b"").decode("utf-8", "replace").strip()
            raise PipelineError(
                "LibreOffice не смог преобразовать .doc в .docx."
                + (f" Ответ: {detail[:200]}" if detail else "")
            )
        return destination

    def _convert_pdf(self, source: Path, destination: Path) -> Path:
        try:
            import fitz  # PyMuPDF
        except ImportError as error:  # pragma: no cover - зависит от окружения
            raise PipelineError("Не установлен PyMuPDF: pip install pymupdf") from error

        try:
            pdf = fitz.open(source)
        except Exception as error:
            raise PipelineError(f"Не удалось открыть PDF: {error}") from error

        try:
            total_pages = pdf.page_count
            pages = min(total_pages, self.max_pdf_pages)
            if pages < total_pages:
                self._log(
                    f"PDF содержит {total_pages} стр., обработаны первые {pages}."
                )
            page_texts: List[str] = []
            for index in range(pages):
                text = pdf[index].get_text("text")
                if text and text.strip():
                    page_texts.append(text.strip())
        finally:
            pdf.close()

        if not page_texts:
            raise PipelineError("В PDF не найден текстовый слой (возможно, это сканы).")

        document = Document()
        document.add_paragraph("\n\n".join(page_texts))
        document.save(str(destination))
        return destination

    # ------------------------------------------------------------ Чтение

    @staticmethod
    def extract_text(docx_path: Path) -> str:
        """Извлекает текст с учётом таблиц (ячейки через « | »)."""
        try:
            document = Document(str(docx_path))
        except Exception as error:
            raise PipelineError(f"Не удалось прочитать .docx: {error}") from error

        blocks: List[str] = []
        for block in _iter_blocks(document):
            if isinstance(block, Paragraph):
                text = block.text.strip()
                if text:
                    blocks.append(text)
                continue

            for row in block.rows:
                cells: List[str] = []
                for cell in row.cells:
                    cell_text = " ".join(
                        paragraph.text.strip()
                        for paragraph in cell.paragraphs
                        if paragraph.text.strip()
                    )
                    # Объединённые ячейки возвращаются повторно — пропускаем дубли.
                    if cell_text and (not cells or cells[-1] != cell_text):
                        cells.append(cell_text)
                if cells:
                    blocks.append(" | ".join(cells))

        return normalize_text("\n\n".join(blocks))

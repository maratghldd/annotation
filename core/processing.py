"""Чтение и подготовка документов: .docx, .doc, .pdf."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import Callable, Iterator, List, Optional, Union

from docx import Document
from docx.document import Document as DocxDocument
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph
from lxml import etree

from .errors import PipelineError
from .text import normalize_text

SUPPORTED_EXTENSIONS = (".docx", ".doc", ".pdf")
_WORD_NAMESPACE = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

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
        ocr_lang: str = "rus+eng",
        ocr_dpi: int = 200,
    ) -> None:
        self._log = log or (lambda message: None)
        self.max_pdf_pages = max_pdf_pages
        self.ocr_lang = ocr_lang
        self.ocr_dpi = ocr_dpi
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
            ocr_pages: List[int] = []
            for index in range(pages):
                page = pdf[index]
                # sort=True даёт более предсказуемый порядок блоков, чем поток PDF.
                text = page.get_text("text", sort=True).strip()
                if not text:
                    text = self._ocr_page(page, index + 1)
                    if text:
                        ocr_pages.append(index + 1)
                if text:
                    page_texts.append(text)
        finally:
            pdf.close()

        if ocr_pages:
            preview = ", ".join(str(number) for number in ocr_pages[:10])
            suffix = "…" if len(ocr_pages) > 10 else ""
            self._log(f"OCR применён к страницам: {preview}{suffix}")

        if not page_texts:
            raise PipelineError(
                "В PDF не найден текст: похоже, это скан без текстового слоя. "
                "Для OCR установите Tesseract и pytesseract "
                "(pip install -r requirements-ocr.txt)."
            )

        document = Document()
        document.add_paragraph("\n\n".join(page_texts))
        document.save(str(destination))
        return destination

    def _ocr_page(self, page, number: int) -> str:
        """Пробует распознать страницу PDF, если нет текстового слоя."""
        try:
            import pytesseract
            from PIL import Image
        except ImportError:
            self._log(
                f"Страница {number}: текста нет, OCR недоступен "
                "(pytesseract/Pillow не установлены)."
            )
            return ""

        try:
            pixmap = page.get_pixmap(dpi=self.ocr_dpi, alpha=False)
            image = Image.frombytes(
                "RGB", (pixmap.width, pixmap.height), pixmap.samples
            )
            try:
                text = pytesseract.image_to_string(image, lang=self.ocr_lang)
            except pytesseract.TesseractError:
                # Например, не установлен языковой пакет rus.
                text = pytesseract.image_to_string(image, lang="eng")
            return text.strip()
        except Exception as error:  # noqa: BLE001 - OCR не должен ронять документ
            self._log(f"Страница {number}: OCR не удался ({error}).")
            return ""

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

        if not blocks:
            # Текст может быть только в надписях, колонтитулах или сносках.
            return DocumentProcessor._extract_raw_text(docx_path)

        return normalize_text("\n\n".join(blocks))

    @staticmethod
    def _extract_raw_text(docx_path: Path) -> str:
        """Аварийное извлечение всего текста из XML пакета .docx.

        Нужно для документов, где python-docx не видит абзацев: текст в
        надписях, колонтитулах, сносках. Порядок и структура при этом теряются.
        """
        try:
            with zipfile.ZipFile(docx_path) as archive:
                names = archive.namelist()
                ordered: List[str] = []
                for name in ("word/document.xml", "word/footnotes.xml"):
                    if name in names:
                        ordered.append(name)
                ordered.extend(
                    sorted(
                        name
                        for name in names
                        if name.startswith("word/header")
                        or name.startswith("word/footer")
                    )
                )

                chunks: List[str] = []
                for name in ordered:
                    try:
                        root = etree.fromstring(archive.read(name))
                    except (etree.XMLSyntaxError, KeyError):
                        continue
                    texts = root.xpath(
                        "//w:t/text()", namespaces={"w": _WORD_NAMESPACE}
                    )
                    joined = " ".join(
                        text.strip() for text in texts if text and text.strip()
                    )
                    if joined and joined not in chunks:
                        chunks.append(joined)
        except (OSError, zipfile.BadZipFile):
            return ""

        return normalize_text("\n\n".join(chunks))

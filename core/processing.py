"""Чтение и подготовка документов: .docx, .doc, .pdf."""
from __future__ import annotations

import io
import math
import os
import shutil
import subprocess
import tempfile
import threading
import zipfile
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Optional, Tuple, Union

from docx import Document
from docx.document import Document as DocxDocument
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph
from lxml import etree

from .errors import Cancelled, PipelineError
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

_TESSERACT_CANDIDATES = (
    r"C:\Program Files\Tesseract-OCR\tesseract.exe",
    r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    "/usr/bin/tesseract",
    "/usr/local/bin/tesseract",
    "/opt/homebrew/bin/tesseract",
)

_IMAGE_MAGIC = (
    b"\xff\xd8\xff",  # JPEG
    b"\x89PNG\r\n\x1a\n",  # PNG
    b"GIF87a",
    b"GIF89a",
    b"BM",  # BMP
    b"II*\x00",  # TIFF little-endian
    b"MM\x00*",  # TIFF big-endian
)

_MIN_OCR_IMAGE_SIDE = 250
_MIN_OCR_IMAGE_AREA = 120_000
_MAX_OCR_IMAGE_PIXELS = 40_000_000

# Кеш извлечённого текста: чат не должен повторно запускать OCR на каждый вопрос.
_TEXT_CACHE: Dict[Tuple[str, float, int, str], Tuple[str, bool]] = {}
_TEXT_CACHE_LOCK = threading.Lock()
_MAX_TEXT_CACHE = 32


def find_libreoffice() -> Optional[str]:
    """Ищет исполняемый файл LibreOffice."""
    for candidate in _LIBREOFFICE_CANDIDATES:
        if Path(candidate).exists():
            return candidate
    found = shutil.which("soffice") or shutil.which("libreoffice")
    return found


def find_tesseract() -> Optional[str]:
    """Ищет исполняемый файл Tesseract."""
    configured = os.environ.get("TESSERACT_CMD")
    if configured and Path(configured).exists():
        return configured
    for candidate in _TESSERACT_CANDIDATES:
        if Path(candidate).exists():
            return candidate
    local_appdata = os.environ.get("LOCALAPPDATA")
    if local_appdata:
        for folder in ("Tesseract-OCR", r"Programs\Tesseract-OCR"):
            candidate = Path(local_appdata) / folder / "tesseract.exe"
            if candidate.exists():
                return str(candidate)
    return shutil.which("tesseract")


def _looks_like_image(path: Path) -> bool:
    """Определяет изображение по сигнатуре, независимо от расширения."""
    try:
        with open(path, "rb") as handle:
            header = handle.read(16)
    except OSError:
        return False
    if header.startswith(b"RIFF") and header[8:12] == b"WEBP":
        return True
    return any(header.startswith(magic) for magic in _IMAGE_MAGIC)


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
        max_files: int = 5000,
    ) -> None:
        self._log = log or (lambda message: None)
        self.max_pdf_pages = max_pdf_pages
        self.ocr_lang = ocr_lang
        self.ocr_dpi = ocr_dpi
        self.max_files = max_files
        self.libreoffice_path = find_libreoffice()
        self.tesseract_path = find_tesseract()
        self.ocr_used = False
        self._ocr_warning_logged = False

    # ------------------------------------------------------------ Поиск файлов

    @staticmethod
    def find_files(
        root: Path,
        limit: Optional[int] = None,
        cancel: Optional[Callable[[], bool]] = None,
    ) -> List[Path]:
        """Все поддерживаемые документы в папке, включая вложенные."""
        files: List[Path] = []
        for index, path in enumerate(root.rglob("*")):
            if cancel is not None and index % 100 == 0 and cancel():
                raise Cancelled()
            if not path.is_file():
                continue
            if any(part.startswith(".") for part in path.relative_to(root).parts):
                continue
            if path.name.startswith("~$"):
                continue
            if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
                continue
            files.append(path)
            if limit and len(files) >= limit:
                break
        files.sort(key=lambda item: str(item.relative_to(root)).casefold())
        return files

    # ------------------------------------------------------------ Подготовка

    def prepare(self, source: Path, target_root: Path, relative: Path) -> Path:
        """Копирует/конвертирует документ в target_root, сохраняя структуру папок."""
        self.ocr_used = False
        relative = Path(relative)
        destination_dir = target_root / relative.parent
        destination_dir.mkdir(parents=True, exist_ok=True)
        destination = destination_dir / (relative.stem + ".docx")

        if source.resolve() == destination.resolve():
            return source

        if _looks_like_image(source):
            return self._convert_image(source, destination)

        suffix = source.suffix.lower()
        if suffix == ".docx":
            shutil.copy2(source, destination)
            return destination
        if suffix == ".doc":
            return self._convert_doc(source, destination)
        if suffix == ".pdf":
            return self._convert_pdf(source, destination)
        raise PipelineError(f"Формат {suffix or 'без расширения'} не поддерживается.")

    def _convert_image(self, source: Path, destination: Path) -> Path:
        """Файл с расширением документа, но внутри изображение: распознаём OCR."""
        try:
            from PIL import Image
        except ImportError as error:  # pragma: no cover
            raise PipelineError(
                "Для OCR изображений установите Pillow и pytesseract: "
                "pip install -r requirements-ocr.txt"
            ) from error

        try:
            image = Image.open(source)
            if image.width * image.height > _MAX_OCR_IMAGE_PIXELS:
                raise PipelineError(
                    "Изображение слишком большое для OCR "
                    f"({image.width}×{image.height}). Уменьшите его до 40 мегапикселей."
                )
            image.load()
            image = image.convert("RGB")
        except PipelineError:
            raise
        except Exception as error:
            raise PipelineError(f"Не удалось открыть изображение: {error}") from error

        text = self._ocr_image(image, source.name)
        if not text:
            raise PipelineError(
                "Файл является изображением, но текст на нём распознать не удалось. "
                "Проверьте, установлен ли Tesseract с русским языком."
            )

        self._log("Файл распознан как изображение, текст получен через OCR.")
        document = Document()
        document.add_paragraph(text)
        document.save(str(destination))
        return destination

    def _convert_doc(self, source: Path, destination: Path) -> Path:
        if not self.libreoffice_path:
            raise PipelineError(
                "Для .doc нужен LibreOffice, но он не найден. "
                "Установите LibreOffice или сохраните документ как .docx."
            )
        # Отдельный профиль LibreOffice: не конфликтует с уже открытым офисом.
        if destination.exists():
            destination.unlink()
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
        if completed.returncode != 0:
            detail = (completed.stderr or b"").decode("utf-8", "replace").strip()
            raise PipelineError(
                f"LibreOffice завершился с кодом {completed.returncode}."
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
                # Если текстовый слой почти пустой (скан с номерами страниц),
                # пробуем OCR и берём вариант, где текста больше.
                if len(text) < 80:
                    ocr_text = self._ocr_page(page, index + 1)
                    if ocr_text and len(ocr_text) > len(text):
                        text = ocr_text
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
        """Распознаёт страницу PDF, если текстового слоя нет или он пустой."""
        try:
            from PIL import Image
        except ImportError:
            self._warn_ocr_unavailable()
            return ""

        try:
            dpi = self.ocr_dpi
            estimated = (
                page.rect.width * dpi / 72.0
            ) * (page.rect.height * dpi / 72.0)
            if estimated > _MAX_OCR_IMAGE_PIXELS:
                dpi = max(100, int(dpi * math.sqrt(_MAX_OCR_IMAGE_PIXELS / estimated)))
            pixmap = page.get_pixmap(dpi=dpi, alpha=False)
            image = Image.frombytes(
                "RGB", (pixmap.width, pixmap.height), pixmap.samples
            )
            return self._ocr_image(image, f"стр. {number}")
        except Exception as error:  # noqa: BLE001 - OCR не должен ронять документ
            self._log(f"Страница {number}: OCR не удался ({error}).")
            return ""

    def _configure_ocr(self) -> bool:
        """Настраивает pytesseract и путь к языковым данным."""
        try:
            import pytesseract
        except ImportError:
            self._warn_ocr_unavailable()
            return False

        if self.tesseract_path:
            pytesseract.pytesseract.tesseract_cmd = self.tesseract_path

        # На Windows языковые пакеты часто лежат в пользовательской папке.
        if not os.environ.get("TESSDATA_PREFIX"):
            local_appdata = os.environ.get("LOCALAPPDATA")
            if local_appdata:
                user_tessdata = Path(local_appdata) / "Tesseract-OCR" / "tessdata"
                if (user_tessdata / "rus.traineddata").exists():
                    os.environ["TESSDATA_PREFIX"] = str(user_tessdata)

        return True

    def _warn_ocr_unavailable(self) -> None:
        if self._ocr_warning_logged:
            return
        self._ocr_warning_logged = True
        self._log(
            "OCR недоступен: установите Tesseract и pytesseract "
            "(pip install -r requirements-ocr.txt)."
        )

    def _ocr_image(self, image, label: str) -> str:
        """Распознаёт PIL-изображение. Возвращает пустую строку при неудаче."""
        if not self._configure_ocr():
            return ""

        import pytesseract

        try:
            if max(image.size) > 4000:
                image = image.copy()
                image.thumbnail((4000, 4000))
            try:
                text = pytesseract.image_to_string(
                    image, lang=self.ocr_lang, timeout=120
                )
            except pytesseract.TesseractError:
                # Например, не установлен языковой пакет rus.
                text = pytesseract.image_to_string(
                    image, lang="eng", timeout=120
                )
        except Exception as error:  # noqa: BLE001
            self._log(f"OCR ({label}): не удался ({error}).")
            return ""

        text = text.strip()
        if text:
            self.ocr_used = True
        return text

    def _ocr_docx_images(self, docx_path: Path) -> str:
        """OCR встроенных изображений .docx (сканы, вставленные как картинки)."""
        try:
            from PIL import Image
        except ImportError:
            self._warn_ocr_unavailable()
            return ""

        try:
            archive = zipfile.ZipFile(docx_path)
        except (OSError, zipfile.BadZipFile):
            return ""

        texts: List[str] = []
        try:
            media = sorted(
                name for name in archive.namelist() if name.startswith("word/media/")
            )
            for name in media:
                try:
                    data = archive.read(name)
                except (KeyError, OSError):
                    continue
                if len(data) < 8000:
                    continue
                try:
                    image = Image.open(io.BytesIO(data))
                    width, height = image.size
                    if (
                        min(width, height) < _MIN_OCR_IMAGE_SIDE
                        or width * height < _MIN_OCR_IMAGE_AREA
                        or width * height > _MAX_OCR_IMAGE_PIXELS
                    ):
                        continue
                    image.load()
                    image = image.convert("RGB")
                except Exception:
                    continue
                text = self._ocr_image(image, name.rsplit("/", 1)[-1])
                if text and text not in texts:
                    texts.append(text)
        finally:
            archive.close()

        return normalize_text("\n\n".join(texts))

    # ------------------------------------------------------------ Чтение

    def extract_text(self, docx_path: Path) -> str:
        """Извлекает текст с кешированием: OCR не повторяется для чата."""
        cache_key = None
        try:
            stat = docx_path.stat()
            cache_key = (
                str(docx_path.resolve()),
                stat.st_mtime,
                stat.st_size,
                self.ocr_lang,
            )
        except OSError:
            pass

        if cache_key is not None:
            with _TEXT_CACHE_LOCK:
                cached = _TEXT_CACHE.get(cache_key)
            if cached is not None:
                text, used_ocr = cached
                self.ocr_used = self.ocr_used or used_ocr
                return text

        text = self._extract_text_uncached(docx_path)

        if cache_key is not None:
            with _TEXT_CACHE_LOCK:
                _TEXT_CACHE[cache_key] = (text, self.ocr_used)
                while len(_TEXT_CACHE) > _MAX_TEXT_CACHE:
                    _TEXT_CACHE.pop(next(iter(_TEXT_CACHE)))

        return text

    def _extract_text_uncached(self, docx_path: Path) -> str:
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

        text = normalize_text("\n\n".join(blocks))

        # Мало текста — вероятно, документ состоит из сканов-картинок.
        if len(text) < 200:
            ocr_text = self._ocr_docx_images(docx_path)
            if ocr_text:
                self._log("Текст распознан OCR из изображений внутри .docx.")
                text = normalize_text("\n\n".join(part for part in (text, ocr_text) if part))

        if not text:
            # Текст может быть только в надписях, колонтитулах или сносках.
            text = self._extract_raw_text(docx_path)

        return text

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

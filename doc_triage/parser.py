"""Local-only text extraction for PDFs, images, and text documents."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps
from pypdf import PdfReader

SUPPORTED_PDF_EXTENSIONS = {".pdf"}
SUPPORTED_IMAGE_EXTENSIONS = {".bmp", ".jpeg", ".jpg", ".png", ".tif", ".tiff", ".webp"}
SUPPORTED_TEXT_EXTENSIONS = {".csv", ".log", ".md", ".text", ".txt"}
SUPPORTED_EXTENSIONS = (
    SUPPORTED_PDF_EXTENSIONS | SUPPORTED_IMAGE_EXTENSIONS | SUPPORTED_TEXT_EXTENSIONS
)


class ExtractionError(RuntimeError):
    """Raised when a supported document cannot be read or yields no text."""


class OCRUnavailableError(ExtractionError):
    """Raised when OCR is required but Tesseract is unavailable."""


@dataclass(frozen=True, slots=True)
class ExtractedText:
    text: str
    used_ocr: bool = False


def _require_tesseract() -> None:
    if shutil.which("tesseract") is None:
        raise OCRUnavailableError(
            "Tesseract is required for this scanned document. Install it with "
            "`brew install tesseract`."
        )


def _ocr_image(image: Image.Image, language: str) -> str:
    _require_tesseract()
    try:
        import pytesseract

        prepared = ImageOps.exif_transpose(image).convert("L")
        try:
            return pytesseract.image_to_string(prepared, lang=language).strip()
        finally:
            prepared.close()
    except pytesseract.TesseractNotFoundError as exc:
        raise OCRUnavailableError("Tesseract executable was not found") from exc
    except pytesseract.TesseractError as exc:
        raise ExtractionError(f"Tesseract OCR failed: {exc}") from exc


def _render_pdf_first_page(path: Path, dpi: int) -> Image.Image:
    """Render with pdf2image/Poppler, falling back to bundled pypdfium2 wheels."""
    try:
        from pdf2image import convert_from_path
        from pdf2image.exceptions import (
            PDFInfoNotInstalledError,
            PDFPageCountError,
            PDFPopplerTimeoutError,
            PDFSyntaxError,
        )

        pages = convert_from_path(path, dpi=dpi, first_page=1, last_page=1, fmt="png", timeout=60)
        if pages:
            return pages[0]
    except (
        PDFInfoNotInstalledError,
        PDFPageCountError,
        PDFPopplerTimeoutError,
        PDFSyntaxError,
        OSError,
    ):
        pass

    try:
        import pypdfium2 as pdfium

        pdf = pdfium.PdfDocument(path)
        if len(pdf) == 0:
            raise ExtractionError("PDF contains no pages")
        page = pdf[0]
        bitmap = page.render(scale=dpi / 72)
        image = bitmap.to_pil()
        # Detach image storage before native PDFium objects are released.
        detached = image.copy()
        bitmap.close()
        page.close()
        pdf.close()
        return detached
    except ExtractionError:
        raise
    except Exception as exc:
        raise ExtractionError(
            "Could not render the scanned PDF with pdf2image or pypdfium2"
        ) from exc


def extract_pdf(
    path: Path,
    *,
    max_pages: int = 3,
    ocr_threshold: int = 50,
    ocr_language: str = "eng",
    ocr_dpi: int = 220,
) -> ExtractedText:
    try:
        reader = PdfReader(path)
        page_text = []
        for page in reader.pages[:max_pages]:
            page_text.append(page.extract_text() or "")
        text = "\n\n".join(page_text).strip()
    except (OSError, ValueError) as exc:
        raise ExtractionError(f"Could not read PDF: {exc}") from exc
    except Exception as exc:
        raise ExtractionError(f"PDF text extraction failed: {exc}") from exc

    if len(text) >= ocr_threshold:
        return ExtractedText(text=text)

    image = _render_pdf_first_page(path, ocr_dpi)
    try:
        ocr_text = _ocr_image(image, ocr_language)
    finally:
        image.close()
    if not ocr_text:
        raise ExtractionError("No text was found by PDF extraction or OCR")
    return ExtractedText(text=ocr_text, used_ocr=True)


def extract_image(path: Path, *, ocr_language: str = "eng") -> ExtractedText:
    try:
        with Image.open(path) as image:
            text = _ocr_image(image, ocr_language)
    except OCRUnavailableError:
        raise
    except (OSError, ValueError) as exc:
        raise ExtractionError(f"Could not read image: {exc}") from exc
    if not text:
        raise ExtractionError("OCR found no text in the image")
    return ExtractedText(text=text, used_ocr=True)


def extract_text_file(path: Path) -> ExtractedText:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ExtractionError(f"Could not read text file: {exc}") from exc
    if b"\x00" in raw[:4096]:
        raise ExtractionError("File appears to be binary")

    for encoding in ("utf-8-sig", "utf-8", "mac-roman", "latin-1"):
        try:
            text = raw.decode(encoding).strip()
            break
        except UnicodeDecodeError:
            continue
    else:  # pragma: no cover - latin-1 decodes every byte
        raise ExtractionError("Could not determine text encoding")
    if not text:
        raise ExtractionError("Text file is empty")
    return ExtractedText(text=text)


def extract_document(path: Path, *, ocr_language: str = "eng") -> ExtractedText:
    """Extract useful text without sending any document data over the network."""
    path = path.expanduser()
    if not path.is_file():
        raise ExtractionError(f"Not a readable file: {path}")
    suffix = path.suffix.lower()
    if suffix in SUPPORTED_PDF_EXTENSIONS:
        return extract_pdf(path, ocr_language=ocr_language)
    if suffix in SUPPORTED_IMAGE_EXTENSIONS:
        return extract_image(path, ocr_language=ocr_language)
    if suffix in SUPPORTED_TEXT_EXTENSIONS:
        return extract_text_file(path)
    raise ExtractionError(f"Unsupported file type: {suffix or '(no extension)'}")


def truncate_for_llm(text: str, *, max_tokens: int = 2500) -> str:
    """Conservatively cap text using a dependency-free ~4 chars/token estimate."""
    max_characters = max_tokens * 4
    if len(text) <= max_characters:
        return text
    head_size = int(max_characters * 0.8)
    tail_size = max_characters - head_size
    return f"{text[:head_size]}\n\n[... content truncated ...]\n\n{text[-tail_size:]}"

from pathlib import Path

import pytest
from PIL import Image

from doc_triage import parser
from doc_triage.parser import ExtractionError, extract_pdf, extract_text_file, truncate_for_llm


def test_extract_text_with_utf8_bom(tmp_path: Path) -> None:
    path = tmp_path / "note.txt"
    path.write_bytes(b"\xef\xbb\xbfHello private document")
    assert extract_text_file(path).text == "Hello private document"


def test_reject_binary_text_file(tmp_path: Path) -> None:
    path = tmp_path / "bad.txt"
    path.write_bytes(b"hello\x00world")
    with pytest.raises(ExtractionError, match="binary"):
        extract_text_file(path)


def test_truncation_preserves_head_and_tail() -> None:
    value = "A" * 80 + "B" * 80
    result = truncate_for_llm(value, max_tokens=10)
    assert result.startswith("A")
    assert result.endswith("B" * 8)
    assert "content truncated" in result


def test_pdf_reads_only_first_three_pages(monkeypatch, tmp_path: Path) -> None:
    class Page:
        def __init__(self, text: str) -> None:
            self.text = text

        def extract_text(self) -> str:
            return self.text

    class Reader:
        pages = [Page("A" * 60), Page("second"), Page("third"), Page("must not appear")]

    monkeypatch.setattr(parser, "PdfReader", lambda path: Reader())
    result = extract_pdf(tmp_path / "mock.pdf")
    assert "second" in result.text
    assert "third" in result.text
    assert "must not appear" not in result.text
    assert result.used_ocr is False


def test_short_pdf_text_triggers_first_page_ocr(monkeypatch, tmp_path: Path) -> None:
    class Page:
        def extract_text(self) -> str:
            return "short"

    class Reader:
        pages = [Page()]

    image = Image.new("RGB", (10, 10), "white")
    monkeypatch.setattr(parser, "PdfReader", lambda path: Reader())
    monkeypatch.setattr(parser, "_render_pdf_first_page", lambda path, dpi: image)
    monkeypatch.setattr(parser, "_ocr_image", lambda rendered, language: "OCR result")

    result = extract_pdf(tmp_path / "mock.pdf")
    assert result.text == "OCR result"
    assert result.used_ocr is True
    with pytest.raises(ValueError, match="closed image"):
        image.getpixel((0, 0))

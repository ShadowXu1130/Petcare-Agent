"""Bounded text extraction for uploaded knowledge files."""

from __future__ import annotations

from io import BytesIO
import os
from pathlib import Path
import re
import shutil
import subprocess

_MAX_PDF_PAGES = 100
_MAX_TEXT_CHARS = 100_000
_MAX_OCR_PAGES = 8


class DocumentParseError(ValueError):
    pass


def _layout_text(text: str) -> str:
    """Preserve simple aligned rows as explicit cells."""
    result: list[str] = []
    pending: list[list[str]] = []

    def flush() -> None:
        if len(pending) >= 2 and len({len(row) for row in pending}) == 1:
            result.extend("| " + " | ".join(row) + " |" for row in pending)
        else:
            result.extend("  ".join(row) for row in pending)
        pending.clear()

    for line in text.splitlines():
        columns = re.split(r" {3,}", line.strip())
        if len(columns) >= 2:
            pending.append(columns)
        else:
            flush()
            result.append(line.strip())
    flush()
    return "\n".join(result).strip()


def _ocr_page(content: bytes, page: int, language: str) -> str:
    renderer = shutil.which("pdftoppm")
    recognizer = shutil.which("tesseract")
    if not renderer or not recognizer:
        raise DocumentParseError("PDF OCR requires local pdftoppm and Tesseract")
    try:
        rendered = subprocess.run(
            [
                renderer,
                "-f",
                str(page),
                "-l",
                str(page),
                "-singlefile",
                "-scale-to",
                "1800",
                "-png",
                "-",
            ],
            input=content,
            capture_output=True,
            check=True,
            timeout=8,
        ).stdout
        recognized = subprocess.run(
            [recognizer, "stdin", "stdout", "-l", language],
            input=rendered,
            capture_output=True,
            check=True,
            timeout=8,
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise DocumentParseError(f"OCR failed on PDF page {page}") from exc
    return recognized.decode("utf-8", errors="replace").strip()


def extract_document_text(filename: str, content: bytes) -> str:
    if not content:
        raise DocumentParseError("Uploaded document is empty")
    suffix = Path(filename).suffix.casefold()
    if suffix in {".md", ".markdown", ".txt"}:
        try:
            return content.decode("utf-8-sig").strip()
        except UnicodeDecodeError as exc:
            raise DocumentParseError("Text document must use UTF-8") from exc
    if suffix != ".pdf":
        raise DocumentParseError("Only PDF, Markdown, and UTF-8 text are supported")
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover - packaging failure
        raise DocumentParseError("PDF support requires the pypdf dependency") from exc
    try:
        reader = PdfReader(BytesIO(content))
        if len(reader.pages) > _MAX_PDF_PAGES:
            raise DocumentParseError(f"PDF exceeds the {_MAX_PDF_PAGES}-page limit")
        ocr_language = os.getenv("KNOWLEDGE_PDF_OCR_LANG", "").strip()
        ocr_images = os.getenv("KNOWLEDGE_PDF_OCR_IMAGES") == "1"
        ocr_pages = 0
        extracted_chars = 0
        pages = []
        for page_number, page in enumerate(reader.pages, start=1):
            text = (
                _layout_text(page.extract_text(extraction_mode="layout") or "")
                if "/Contents" in page
                else ""
            )
            heading = f"## Page {page_number}"
            if ocr_language and (not text or (ocr_images and page.images.keys())):
                ocr_pages += 1
                if ocr_pages > _MAX_OCR_PAGES:
                    raise DocumentParseError(
                        f"PDF exceeds the {_MAX_OCR_PAGES}-page OCR limit"
                    )
                recognized = _ocr_page(content, page_number, ocr_language)
                if not text:
                    text = recognized
                    heading += " (OCR)"
                else:
                    normalized = {
                        " ".join(line.split()).casefold() for line in text.splitlines()
                    }
                    extra = [
                        line.strip()
                        for line in recognized.splitlines()
                        if line.strip()
                        and " ".join(line.split()).casefold() not in normalized
                    ]
                    if extra:
                        text += "\n\nOCR text:\n" + "\n".join(extra)
            if text:
                entry = f"{heading}\n\n{text}"
                extracted_chars += len(entry) + 2
                if extracted_chars > _MAX_TEXT_CHARS:
                    raise DocumentParseError(
                        "Extracted PDF text exceeds the 100,000-character limit"
                    )
                pages.append(entry)
    except DocumentParseError:
        raise
    except Exception as exc:
        raise DocumentParseError("Could not parse the PDF document") from exc
    if not pages:
        raise DocumentParseError("PDF contains no extractable text")
    return "\n\n".join(pages)

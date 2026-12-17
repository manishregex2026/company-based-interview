"""Extracts text from a PDF and splits it into small chunks for the LLM."""
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf  # PyMuPDF

MIN_TEXT_CHARS = 50


class PDFExtractionError(Exception):
    """The PDF could not be read (corrupt, password-protected, scanned, ...)."""


@dataclass
class PageText:
    page: int  # 1-based
    text: str


@dataclass
class Chunk:
    index: int
    pages: list[int] = field(default_factory=list)
    text: str = ""


def extract_pages(path: str | Path) -> list[PageText]:
    try:
        doc = pymupdf.open(str(path))
    except Exception as exc:
        raise PDFExtractionError(f"Could not open the PDF: {exc}") from exc

    with doc:
        if doc.needs_pass:
            raise PDFExtractionError("The PDF is password-protected.")
        pages = [PageText(i + 1, page.get_text("text").strip()) for i, page in enumerate(doc)]

    if sum(len(p.text) for p in pages) < MIN_TEXT_CHARS:
        raise PDFExtractionError("No text found in the PDF (it may be scanned and need OCR).")
    return pages


def _split_text(text: str, max_chars: int) -> list[str]:
    """Splits on paragraphs; a very long paragraph is cut at max_chars."""
    pieces: list[str] = []
    for para in text.split("\n\n"):
        para = para.strip()
        while len(para) > max_chars:
            pieces.append(para[:max_chars])
            para = para[max_chars:]
        if para:
            pieces.append(para)
    return pieces


def chunk_pages(pages: list[PageText], max_chars: int = 2500) -> list[Chunk]:
    chunks: list[Chunk] = []
    current = Chunk(index=0)
    parts: list[str] = []
    size = 0

    def flush() -> None:
        nonlocal current, parts, size
        if parts:
            current.text = "\n\n".join(parts)
            chunks.append(current)
            current = Chunk(index=len(chunks))
            parts, size = [], 0

    for page in pages:
        for piece in _split_text(page.text, max_chars):
            if size + len(piece) > max_chars and parts:
                flush()
            parts.append(piece)
            size += len(piece) + 2
            if page.page not in current.pages:
                current.pages.append(page.page)
    flush()
    return chunks
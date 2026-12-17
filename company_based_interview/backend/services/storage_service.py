import re
from pathlib import Path

from fastapi import HTTPException, UploadFile, status

from backend.core.config import settings

CHUNK_SIZE = 1024 * 1024  # 1 MB


def _upload_dir() -> Path:
    path = Path(settings.UPLOAD_DIR)
    path.mkdir(parents=True, exist_ok=True)
    return path


_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def _safe_stem(name: str | None) -> str:
    """A file and folder name from a company name: letters, digits, spaces and . _ - only (safe on Windows too)."""
    stem = re.sub(r"[^\w .\-]", "", name or "", flags=re.UNICODE).strip(" .")
    stem = re.sub(r"\s+", " ", stem)[:80].strip(" .")
    if not stem:
        return "document"
    return f"_{stem}" if stem.upper() in _RESERVED else stem


def _free_path(folder: Path, stem: str) -> Path:
    """folder/stem.pdf, or stem_2.pdf, stem_3.pdf ... when that name is already used."""
    path = folder / f"{stem}.pdf"
    number = 2
    while path.exists():
        path = folder / f"{stem}_{number}.pdf"
        number += 1
    return path


async def save_pdf(file: UploadFile, name: str | None = None) -> tuple[str, int]:
    """Validates the PDF and saves it as <company>/<company>.pdf. Returns (stored_path, size_bytes)."""
    max_bytes = settings.MAX_PDF_MB * 1024 * 1024

    if not (file.filename or "").lower().endswith(".pdf"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Only .pdf files are allowed.")

    header = await file.read(5)
    if header != b"%PDF-":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "The file is not a valid PDF.")

    stem = _safe_stem(name)
    folder = _upload_dir() / stem
    folder.mkdir(parents=True, exist_ok=True)  # created on the first upload of this company, after the PDF passed the checks
    dest = _free_path(folder, stem)
    size = len(header)
    try:
        with dest.open("xb") as out:
            out.write(header)
            while chunk := await file.read(CHUNK_SIZE):
                size += len(chunk)
                if size > max_bytes:
                    raise HTTPException(
                        status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        f"File is larger than {settings.MAX_PDF_MB} MB.",
                    )
                out.write(chunk)
    except BaseException:
        dest.unlink(missing_ok=True)
        try:
            folder.rmdir()  # only removed when it is empty
        except OSError:
            pass
        raise

    return str(dest), size
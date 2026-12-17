"""Deletes one company and everything that belongs to it."""
import logging
from pathlib import Path

from sqlalchemy import column, delete, func, select, table
from sqlalchemy.orm import Session

from backend.core.config import Settings
from backend.models.question_bank import Company, Document, JobRole, Question
from backend.services.storage_service import _safe_stem

log = logging.getLogger(__name__)

_cb_interviews = table("cb_interviews", column("cb_company_id"))


def delete_company(db: Session, company: Company) -> dict[str, int]:
    """Deletes the company, its roles, questions, documents and interviews. The caller commits.

    Returns how many rows of each kind were removed. The PDF files are removed by remove_company_files()
    after the commit, so a failed delete never loses a file.
    """
    role_ids = select(JobRole.id).where(JobRole.company_id == company.id)
    counts = {
        "interviews": db.scalar(
            select(func.count()).select_from(_cb_interviews).where(_cb_interviews.c.cb_company_id == company.id)
        ) or 0,
        "questions": db.scalar(select(func.count()).select_from(Question).where(Question.company_id == company.id)) or 0,
        "roles": db.scalar(select(func.count()).select_from(JobRole).where(JobRole.company_id == company.id)) or 0,
        "documents": db.scalar(select(func.count()).select_from(Document).where(Document.company_id == company.id)) or 0,
    }
    # Order matters. Sessions, answers, evaluations and reports follow the config (ON DELETE CASCADE);
    # question-role links follow the question or the role; extraction jobs follow the document.
    # cb_interviews rows go first: their config, questions, results and report follow (ON DELETE CASCADE).
    db.execute(delete(_cb_interviews).where(_cb_interviews.c.cb_company_id == company.id))
    db.execute(delete(Question).where(Question.company_id == company.id))
    db.execute(delete(Document).where(Document.company_id == company.id))
    db.execute(delete(JobRole).where(JobRole.company_id == company.id))
    db.execute(delete(Company).where(Company.id == company.id))
    return counts


def company_pdf_paths(db: Session, company: Company) -> list[str]:
    return [p for p in db.scalars(select(Document.stored_path).where(Document.company_id == company.id)) if p]


def remove_company_files(stored_paths: list[str], company_name: str) -> int:
    """Deletes the company's PDFs and its upload folder when it is empty. Never raises."""
    removed = 0
    for raw in stored_paths:
        try:
            path = Path(raw)
            if path.is_file():
                path.unlink()
                removed += 1
        except OSError:
            log.warning("Could not delete the file %s", raw)
    folder = Path(Settings().UPLOAD_DIR) / _safe_stem(company_name)
    try:
        folder.rmdir()  # only works when the folder is empty
    except OSError:
        pass
    return removed

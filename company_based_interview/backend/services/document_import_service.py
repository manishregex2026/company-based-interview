"""Parses an uploaded company PDF and saves its roles and questions under that company."""
import logging
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.core.config import Settings
from backend.models.enums import DocumentStatus, JobStatus
from backend.models.question_bank import Document, ExtractionJob, Question
from backend.schemas.company import ImportResult
from backend.services.import_service import import_parsed
from backend.services.level_headings import apply_level_headings
from backend.services.compensation_service import fill_missing_compensation
from backend.services.pdf_llm_parser import llm_parse_pages
from backend.services.pdf_service import extract_pages
from backend.services.table_parser import parse_pages, question_hash


log = logging.getLogger(__name__)


class ImportRejected(Exception):
    """The PDF could not be read with the supported table layout."""

    def __init__(self, warnings: list[str]) -> None:
        super().__init__("; ".join(warnings[:5]))
        self.warnings = warnings


def _read_with_llm(pages, problems: list[str]):
    """The table parser did not understand the layout: let the LLM read the PDF."""
    if not Settings().PDF_LLM_FALLBACK:
        raise ImportRejected(problems)
    log.warning("The table parser does not know this PDF layout (%s). Reading it with the LLM.", "; ".join(problems[:3])[:300])
    try:
        result = llm_parse_pages(pages)
    except Exception as exc:
        log.exception("Reading the PDF with the LLM failed")
        raise ImportRejected(problems + [f"Reading it with the LLM also failed: {exc}"]) from exc
    if not result.questions:
        raise ImportRejected(problems + ["The LLM found no questions in this PDF."])
    return result


def _remove_stale_questions(db: Session, doc: Document, result) -> int:
    """Deletes questions of this company that came from an earlier import of the same file and are not in this PDF."""
    wanted = {question_hash(q.question_text) for q in result.questions}
    same_file = select(Document.id).where(
        Document.company_id == doc.company_id, Document.original_filename == doc.original_filename
    )
    stale = list(db.scalars(
        select(Question).where(
            Question.company_id == doc.company_id,
            Question.document_id.in_(same_file),
            Question.text_hash.not_in(wanted),
        )
    ))
    for question in stale:
        db.delete(question)
    if stale:
        log.info("Removed %d questions of %r that are not in the PDF any more", len(stale), doc.original_filename)
    return len(stale)


def import_document(db: Session, doc: Document) -> ImportResult:
    """The caller commits. Safe to repeat: questions already in this company's bank are skipped."""
    if doc.company_id is None:
        raise ValueError("This document is not linked to a company.")

    pages = extract_pages(doc.stored_path)
    result = parse_pages(pages)
    problems = list(result.warnings)
    if not problems and (not result.roles or not result.questions):
        problems = ["No roles or questions were found in this PDF."]
    if problems:
        result = _read_with_llm(pages, problems)

    fill_missing_compensation(result, pages, use_llm=Settings().PDF_LLM_FALLBACK)

    apply_level_headings(result, pages)

    job = ExtractionJob(document_id=doc.id, status=JobStatus.RUNNING, started_at=datetime.now(timezone.utc))
    db.add(job)
    db.flush()

    summary = import_parsed(
        db, result, document_id=doc.id, extraction_job_id=job.id, company_id=doc.company_id
    )

    removed = _remove_stale_questions(db, doc, result)

    job.status = JobStatus.COMPLETED
    job.questions_found = summary.questions_added
    job.finished_at = datetime.now(timezone.utc)
    doc.status = DocumentStatus.DONE

    return ImportResult(
        parsed_roles=len(result.roles),
        raw_questions=result.raw_count,
        duplicates_skipped=result.duplicates_skipped,
        unique_questions=len(result.questions),
        roles_created=summary.roles_created,
        roles_updated=summary.roles_updated,
        questions_added=summary.questions_added,
        questions_existing=summary.questions_existing,
        links_added=summary.links_added,
        unknown_roles=summary.unknown_roles,
        levels_classified=summary.levels_classified,
        questions_removed=removed,
    )

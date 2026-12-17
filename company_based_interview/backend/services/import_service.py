"""Saves parsed PDF data to the DB: upserts roles, inserts unique questions (pending) and role links."""
import logging
import re
import uuid
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models.enums import QuestionStatus
from backend.models.question_bank import JobRole, Question
from backend.core.config import Settings
from backend.services.level_classifier import apply_levels
from backend.services.table_parser import ParsedRole, ParseResult, question_hash


def _col_len(column: str, default: int = 120) -> int:
    """Real size of a job_roles column, read from the model."""
    try:
        return int(JobRole.__table__.c[column].type.length or default)
    except Exception:
        return default


def _fit(value: str | None, limit: int = 120) -> str | None:
    """Shortens a header value to the column size: a long note is cut at the first ';', then whole words are dropped
    from the end and an open bracket is closed."""
    if value is None:
        return None
    text = re.sub(r"\s+", " ", value).strip()
    if len(text) <= limit:
        return text
    text = text.split(";")[0].strip()
    words = text.split(" ")
    while len(words) > 1:
        candidate = " ".join(words)
        if candidate.count("(") > candidate.count(")"):
            candidate += ")"
        if len(candidate) <= limit:
            return candidate
        words.pop()
    return words[0][:limit]


@dataclass
class ImportSummary:
    roles_created: int = 0
    roles_updated: int = 0
    questions_added: int = 0
    questions_existing: int = 0
    links_added: int = 0
    levels_classified: int = 0
    unknown_roles: list[str] = field(default_factory=list)


def _upsert_role(db: Session, parsed: ParsedRole, company_id: uuid.UUID) -> tuple[JobRole, bool]:
    role = db.scalar(select(JobRole).where(JobRole.company_id == company_id, JobRole.code == parsed.code))
    if role is None:
        role = db.scalar(select(JobRole).where(JobRole.company_id == company_id, JobRole.name == parsed.name))
    created = role is None
    if created:
        role = JobRole(company_id=company_id, name=_fit(parsed.name, _col_len("name")), is_active=True)
        db.add(role)
    role.code = parsed.code
    role.band = _fit(parsed.band, _col_len("band")) or None
    role.level = _fit(parsed.level, _col_len("level")) or None
    role.ctc_text = _fit(parsed.ctc_text, _col_len("ctc_text")) or None
    role.ctc_min_lpa = parsed.ctc_min_lpa
    role.ctc_max_lpa = parsed.ctc_max_lpa
    role.details = parsed.details
    return role, created


def import_parsed(
    db: Session,
    result: ParseResult,
    document_id: uuid.UUID | None = None,
    extraction_job_id: uuid.UUID | None = None,
    *,
    company_id: uuid.UUID,
) -> ImportSummary:
    """The caller commits. Idempotent: re-running will not create duplicate questions."""
    summary = ImportSummary()

    role_map: dict[str, JobRole] = {}
    for parsed in result.roles:
        role, created = _upsert_role(db, parsed, company_id)
        role_map[parsed.code] = role
        if created:
            summary.roles_created += 1
        else:
            summary.roles_updated += 1
    db.flush()

    existing = {q.text_hash: q for q in db.scalars(select(Question).where(Question.company_id == company_id))}

    created: list[Question] = []
    for pq in result.questions:
        h = question_hash(pq.question_text)

        if "ALL" in pq.roles:
            target_roles = list(role_map.values())
        else:
            target_roles = []
            for code in pq.roles:
                if code in role_map:
                    target_roles.append(role_map[code])
                elif code not in summary.unknown_roles:
                    summary.unknown_roles.append(code)

        question = existing.get(h)
        if question is None:
            question = Question(
                company_id=company_id,
                document_id=document_id,
                extraction_job_id=extraction_job_id,
                question_text=pq.question_text,
                ideal_answer=None,
                domain=pq.domain or None,
                difficulty=f"L{pq.level}" if pq.level else None,
                status=QuestionStatus.PENDING,
                source_page=pq.page,
                text_hash=h,
                round=pq.round,
                leadership_principle=pq.leadership_principle,
                level=pq.level,
            )
            question.job_roles = target_roles
            db.add(question)
            existing[h] = question
            question.pdf_hint = pq.difficulty  # only a hint for the LLM, not saved
            created.append(question)
            summary.questions_added += 1
            summary.links_added += len(target_roles)
        else:
            summary.questions_existing += 1
            if pq.level is not None and question.level != pq.level:  # the PDF states the level: it wins
                question.level = pq.level
                question.difficulty = f"L{pq.level}"
            for role in target_roles:
                if role not in question.job_roles:
                    question.job_roles.append(role)
                    summary.links_added += 1

    unlabeled = [q for q in created if q.level is None]
    if unlabeled and Settings().AUTO_CLASSIFY_LEVELS:
        try:
            summary.levels_classified = apply_levels(unlabeled)
        except Exception:  # the import must still work when the LLM is unavailable
            logging.getLogger(__name__).exception("Could not detect levels with the LLM")

    db.flush()
    return summary

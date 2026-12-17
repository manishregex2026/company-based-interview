
import uuid
from collections import Counter
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, selectinload

from backend.models.enums import QuestionStatus
from backend.models.question_bank import JobRole, Question
from backend.routes.deps import get_db
from backend.schemas.question import (
    BulkApproveRequest,
    BulkApproveResult,
    QuestionOut,
    QuestionPage,
    QuestionSummary,
    QuestionUpdate,
    RejectRequest,
)
from backend.services.level_classifier import apply_levels
from backend.services.table_parser import question_hash

router = APIRouter(prefix="/questions", tags=["questions"])


def _out(q: Question) -> QuestionOut:
    return QuestionOut(
        id=q.id,
        question_text=q.question_text,
        domain=q.domain,
        difficulty=q.difficulty,
        level=q.level,
        status=q.status,
        round=q.round,
        leadership_principle=q.leadership_principle,
        source_page=q.source_page,
        rejection_reason=q.rejection_reason,
        roles=sorted(r.code or r.name for r in q.job_roles),
        created_at=q.created_at,
    )


def _get_or_404(db: Session, question_id: uuid.UUID) -> Question:
    q = db.scalar(select(Question).options(selectinload(Question.job_roles)).where(Question.id == question_id))
    if q is None:
        raise HTTPException(status_code=404, detail="Question not found")
    return q


@router.get("", response_model=QuestionPage)
def list_questions(
    status: QuestionStatus | None = None,
    level: str | None = Query(default=None, max_length=10),
    domain: str | None = Query(default=None, max_length=120),
    role_code: str | None = Query(default=None, max_length=100),
    company_id: uuid.UUID | None = None,
    search: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    conds = []
    if status:
        conds.append(Question.status == status)
    if level == "none":
        conds.append(Question.level.is_(None))
    elif level and level.isdigit():
        conds.append(Question.level == int(level))
    if domain:
        conds.append(Question.domain == domain)
    if company_id:
        conds.append(Question.company_id == company_id)
    if role_code:
        conds.append(Question.job_roles.any(JobRole.code == role_code))
    if search:
        conds.append(Question.question_text.ilike(f"%{search}%"))

    total = db.scalar(select(func.count()).select_from(Question).where(*conds)) or 0
    rows = db.scalars(
        select(Question)
        .options(selectinload(Question.job_roles))
        .where(*conds)
        .order_by(Question.created_at, Question.id)
        .limit(limit)
        .offset(offset)
    ).all()
    return QuestionPage(items=[_out(q) for q in rows], total=total, limit=limit, offset=offset)


@router.get("/summary", response_model=QuestionSummary)
def summary(company_id: uuid.UUID | None = None, db: Session = Depends(get_db)):
    scope = [Question.company_id == company_id] if company_id else []
    by_status = {s.value: c for s, c in db.execute(select(Question.status, func.count()).where(*scope).group_by(Question.status))}
    by_level = {}
    for lv, c in db.execute(select(Question.level, func.count()).where(*scope).group_by(Question.level).order_by(Question.level)):
        by_level[f"L{lv}" if lv else "No level"] = c
    return QuestionSummary(total=sum(by_status.values()), by_status=by_status, by_level=by_level)


@router.post("/classify-levels")
def classify_question_levels(
    company_id: uuid.UUID = Query(...),
    role_code: str | None = Query(default=None, max_length=100),
    only_missing: bool = True,
    db: Session = Depends(get_db),
):
    """Let the AI decide the level (L1-L6) of questions. By default only questions that have no level yet."""
    stmt = select(Question).options(selectinload(Question.job_roles)).where(Question.company_id == company_id)
    if only_missing:
        stmt = stmt.where(Question.level.is_(None))
    rows = list(db.scalars(stmt.order_by(Question.created_at).limit(2000)))
    if role_code:
        rows = [q for q in rows if any(r.code == role_code for r in q.job_roles)]
    try:
        changed = apply_levels(rows)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    db.commit()
    return {"checked": len(rows), "classified": changed, "by_level": dict(sorted(Counter(q.level for q in rows if q.level).items()))}


@router.post("/bulk-approve", response_model=BulkApproveResult)
def bulk_approve(body: BulkApproveRequest, company_id: uuid.UUID | None = None, db: Session = Depends(get_db)):
    if body.ids:
        conds = [Question.id.in_(body.ids)]
    else:
        if company_id is None:
            raise HTTPException(status_code=422, detail="company_id is required to approve all pending questions")
        conds = [Question.status == QuestionStatus.PENDING, Question.company_id == company_id]
        if body.role_code:
            conds.append(Question.job_roles.any(JobRole.code == body.role_code))
    result = db.execute(
        update(Question)
        .where(*conds)
        .values(status=QuestionStatus.APPROVED, reviewed_at=datetime.now(timezone.utc), rejection_reason=None)
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return BulkApproveResult(approved=result.rowcount or 0)


@router.get("/{question_id}", response_model=QuestionOut)
def get_question(question_id: uuid.UUID, db: Session = Depends(get_db)):
    return _out(_get_or_404(db, question_id))


@router.patch("/{question_id}", response_model=QuestionOut)
def update_question(question_id: uuid.UUID, body: QuestionUpdate, db: Session = Depends(get_db)):
    q = _get_or_404(db, question_id)
    changes = body.model_dump(exclude_unset=True)

    if "question_text" in changes:
        if changes["question_text"] is None:
            raise HTTPException(status_code=422, detail="question_text cannot be null")
        text = " ".join(changes["question_text"].split())
        new_hash = question_hash(text)
        clash = db.scalar(
            select(Question.id).where(
                Question.company_id == q.company_id, Question.text_hash == new_hash, Question.id != q.id
            )
        )
        if clash is not None:
            raise HTTPException(status_code=409, detail="This question already exists")
        q.question_text, q.text_hash = text, new_hash
    if "domain" in changes:
        q.domain = (changes["domain"] or "").strip() or None
    if "level" in changes:
        q.level = changes["level"]  # None clears the level
        q.difficulty = f"L{q.level}" if q.level is not None else None
    if "round" in changes:
        q.round = (changes["round"] or "").strip() or None

    db.commit()
    return _out(_get_or_404(db, question_id))


@router.post("/{question_id}/approve", response_model=QuestionOut)
def approve(question_id: uuid.UUID, db: Session = Depends(get_db)):
    q = _get_or_404(db, question_id)
    q.status = QuestionStatus.APPROVED
    q.reviewed_at = datetime.now(timezone.utc)
    q.rejection_reason = None
    db.commit()
    return _out(_get_or_404(db, question_id))


@router.post("/{question_id}/reject", response_model=QuestionOut)
def reject(question_id: uuid.UUID, body: RejectRequest, db: Session = Depends(get_db)):
    q = _get_or_404(db, question_id)
    q.status = QuestionStatus.REJECTED
    q.reviewed_at = datetime.now(timezone.utc)
    q.rejection_reason = body.reason.strip()
    db.commit()
    return _out(_get_or_404(db, question_id))

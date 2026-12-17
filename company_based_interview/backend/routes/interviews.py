
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from backend.models.interview_setup import InterviewConfig, InterviewSession
from backend.routes.deps import get_db
from backend.schemas.interview import InterviewOut, SetupRequest
from backend.services.interview_setup_service import SetupError, create_interview, load_session, to_out

router = APIRouter(prefix="/interviews", tags=["interviews"])


@router.post("/setup", response_model=InterviewOut, status_code=201)
def setup_interview(body: SetupRequest, db: Session = Depends(get_db)):
    try:
        return create_interview(db, body)
    except SetupError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc))


@router.get("", response_model=list[InterviewOut])
def list_interviews(
    candidate_profile_id: str = Query(min_length=1, max_length=64),
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    rows = db.scalars(
        select(InterviewSession)
        .options(
            joinedload(InterviewSession.job_role),
            joinedload(InterviewSession.config).joinedload(InterviewConfig.package_config),
        )
        .where(InterviewSession.candidate_profile_id == candidate_profile_id)
        .order_by(InterviewSession.created_at.desc())
        .limit(limit)
    ).unique()
    return [to_out(s) for s in rows]


@router.get("/{session_id}", response_model=InterviewOut)
def get_interview(session_id: uuid.UUID, db: Session = Depends(get_db)):
    session = load_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Interview not found")
    return to_out(session)

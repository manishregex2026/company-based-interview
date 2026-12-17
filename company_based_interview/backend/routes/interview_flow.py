"""Interview flow over HTTP (text answers). The WebSocket / voice layer will call the same engine."""
import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from backend.core.config import Settings
from backend.routes.dev_tools import _only_in_debug
from backend.routes.deps import get_db
from backend.schemas.flow import AnswerRequest, LogItem, StepResult
from backend.services.evaluator_service import EvaluationError
from backend.services.interview_engine import FlowError, build_log, current_step, start_interview, submit_answer
from backend.services.interview_setup_service import load_session

router = APIRouter(prefix="/interviews", tags=["interview-flow"])
dev_router = APIRouter(prefix="/dev", tags=["dev-only"], dependencies=[Depends(_only_in_debug)])


def _session_or_404(db: Session, session_id: uuid.UUID):
    session = load_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Interview not found")
    return session


def _public(result: StepResult) -> StepResult:
    """The candidate must not see scores. Evaluation is only exposed in DEBUG mode."""
    if not Settings().DEBUG:
        result.evaluation = None
    return result


@router.post("/{session_id}/start", response_model=StepResult)
def start(session_id: uuid.UUID, db: Session = Depends(get_db)):
    session = _session_or_404(db, session_id)
    try:
        return _public(start_interview(db, session))
    except FlowError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc))


@router.get("/{session_id}/current", response_model=StepResult)
def current(session_id: uuid.UUID, db: Session = Depends(get_db)):
    session = _session_or_404(db, session_id)
    try:
        return _public(current_step(db, session))
    except FlowError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc))


@router.post("/{session_id}/answer", response_model=StepResult)
def answer(session_id: uuid.UUID, body: AnswerRequest, db: Session = Depends(get_db)):
    session = _session_or_404(db, session_id)
    try:
        return _public(submit_answer(db, session, body.text))
    except FlowError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc))
    except EvaluationError as exc:
        raise HTTPException(status_code=502, detail=f"{exc} The answer was saved; send it again to retry.")


@dev_router.get("/interviews/{session_id}/log", response_model=list[LogItem])
def interview_log(session_id: uuid.UUID, db: Session = Depends(get_db)):
    return build_log(db, _session_or_404(db, session_id))

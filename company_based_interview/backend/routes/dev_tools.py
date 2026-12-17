
import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from backend.core.config import Settings
from backend.routes.deps import get_db
from backend.schemas.plan import PlanOut
from backend.services.interview_setup_service import load_session
from backend.services.package_service import Mix
from backend.services.selection_service import build_plan


def _only_in_debug() -> None:
    if not Settings().DEBUG:
        raise HTTPException(status_code=404, detail="Not found")


router = APIRouter(prefix="/dev", tags=["dev-only"], dependencies=[Depends(_only_in_debug)])


@router.get("/interviews/{session_id}/plan", response_model=PlanOut)
def interview_plan(session_id: uuid.UUID, db: Session = Depends(get_db)):
    session = load_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Interview not found")
    cfg = session.config
    return build_plan(
        db, cfg.job_role_id, cfg.num_questions, Mix(cfg.easy_pct, cfg.medium_pct, cfg.hard_pct), session.seed, levels=cfg.level_list
    )

"""Interview report endpoint (dev phase: no auth, will be restricted to HR/admin later)."""
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from backend.routes.deps import get_db
from backend.schemas.report import ReportOut, ReportSummary
from backend.services.interview_setup_service import load_session
from backend.services.report_service import build_report, list_reports, save_report

router = APIRouter(prefix="/interviews", tags=["reports"])


@router.get("/{session_id}/report", response_model=ReportOut)
def get_report(session_id: uuid.UUID, db: Session = Depends(get_db)):
    session = load_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Interview not found")
    status_value = getattr(session.status, "value", session.status)
    if status_value != "completed":
        raise HTTPException(status_code=409, detail="Interview is not finished yet.")
    report = build_report(db, session)
    save_report(db, session, report)  # idempotent: keeps the stored report row in sync
    return report


@router.get("/reports/list", response_model=list[ReportSummary])
def stored_reports(db: Session = Depends(get_db), limit: int = Query(50, ge=1, le=200)):
    return list_reports(db, limit)

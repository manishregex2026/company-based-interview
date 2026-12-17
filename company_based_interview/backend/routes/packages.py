
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models.interview_setup import PackageConfig
from backend.models.question_bank import JobRole
from backend.routes.deps import get_db
from backend.schemas.package import PackageOut, PreviewRequest, PreviewResponse
from backend.services.package_service import build_preview

router = APIRouter(prefix="/packages", tags=["packages"])


def _range(body: PreviewRequest):
    lo, hi = body.package_min_lpa, body.package_max_lpa
    if lo is None and hi is None:
        return None
    if lo is None or hi is None or lo > hi:
        raise HTTPException(status_code=422, detail="Send a valid package_min_lpa and package_max_lpa")
    return lo, hi


@router.get("", response_model=list[PackageOut])
def list_packages(db: Session = Depends(get_db)):
    return list(db.scalars(select(PackageConfig).order_by(PackageConfig.min_package_lpa)))


@router.post("/preview", response_model=PreviewResponse)
def preview(body: PreviewRequest, db: Session = Depends(get_db)):
    role = db.get(JobRole, body.job_role_id)
    if role is None:
        raise HTTPException(status_code=404, detail="Role not found")
    try:
        return build_preview(
            db, role, body.expected_package_lpa, body.experience_years, body.num_questions,
            package_range=_range(body),
        )
    except LookupError as exc:
        raise HTTPException(status_code=409, detail=str(exc))

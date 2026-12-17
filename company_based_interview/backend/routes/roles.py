import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.models.enums import QuestionStatus
from backend.models.question_bank import JobRole, Question, question_job_roles
from backend.routes.deps import get_db
from backend.schemas.question import RoleOut, RoleUpdate
from backend.services.level_resolver import role_experience_years, set_role_experience

router = APIRouter(prefix="/roles", tags=["roles"])


def _role_out(role: JobRole, counts: dict[QuestionStatus, int]) -> RoleOut:
    return RoleOut(
        id=role.id,
        name=role.name,
        code=role.code,
        band=role.band,
        level=role.level,
        ctc_min_lpa=role.ctc_min_lpa,
        ctc_max_lpa=role.ctc_max_lpa,
        experience=(role.details or {}).get("EXPERIENCE"),
        experience_min_years=float(role_experience_years(role)[0]) if role_experience_years(role) else None,
        experience_max_years=(
            float(role_experience_years(role)[1])
            if role_experience_years(role) and role_experience_years(role)[1] is not None else None
        ),
        is_active=role.is_active,
        questions_total=sum(counts.values()),
        questions_approved=counts.get(QuestionStatus.APPROVED, 0),
        questions_pending=counts.get(QuestionStatus.PENDING, 0),
        questions_rejected=counts.get(QuestionStatus.REJECTED, 0),
    )


def _counts(db: Session) -> dict[uuid.UUID, dict[QuestionStatus, int]]:
    rows = db.execute(
        select(question_job_roles.c.job_role_id, Question.status, func.count())
        .join(Question, Question.id == question_job_roles.c.question_id)
        .group_by(question_job_roles.c.job_role_id, Question.status)
    ).all()
    out: dict[uuid.UUID, dict[QuestionStatus, int]] = {}
    for role_id, status, n in rows:
        out.setdefault(role_id, {})[status] = n
    return out


@router.get("", response_model=list[RoleOut])
def list_roles(active_only: bool = False, company_id: uuid.UUID | None = None, db: Session = Depends(get_db)):
    stmt = select(JobRole).order_by(JobRole.is_active.desc(), JobRole.code.is_(None), JobRole.name)
    if active_only:
        stmt = stmt.where(JobRole.is_active.is_(True))
    if company_id is not None:
        stmt = stmt.where(JobRole.company_id == company_id)
    counts = _counts(db)
    return [_role_out(r, counts.get(r.id, {})) for r in db.scalars(stmt)]


@router.patch("/{role_id}", response_model=RoleOut)
def update_role(role_id: uuid.UUID, body: RoleUpdate, db: Session = Depends(get_db)):
    role = db.get(JobRole, role_id)
    if role is None:
        raise HTTPException(status_code=404, detail="Role not found")
    sent = body.model_fields_set
    if "is_active" in sent and body.is_active is not None:
        role.is_active = body.is_active
    if "ctc_min_lpa" in sent or "ctc_max_lpa" in sent:
        role.ctc_min_lpa, role.ctc_max_lpa = body.ctc_min_lpa, body.ctc_max_lpa
        role.ctc_text = (
            f"Rs {body.ctc_min_lpa:g}-{body.ctc_max_lpa:g} LPA" if body.ctc_min_lpa is not None else None
        )
    if "experience_min_years" in sent or "experience_max_years" in sent:
        set_role_experience(role, body.experience_min_years, body.experience_max_years)
    db.commit()
    return _role_out(role, _counts(db).get(role.id, {}))

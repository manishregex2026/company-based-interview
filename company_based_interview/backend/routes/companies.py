"""Companies: each company has its own roles and its own question bank."""
import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import column, func, or_, select, table
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.models.enums import QuestionStatus
from backend.models.question_bank import Company, Document, JobRole, Question
from backend.database.session import get_db
from backend.schemas.company import CompanyCreate, CompanyOut, CompanyUpdate
from backend.services.company_service import get_or_create_company, list_companies, slugify
from backend.services.company_delete_service import company_pdf_paths, delete_company, remove_company_files

router = APIRouter(prefix="/companies", tags=["companies"])


def _to_out(db: Session, companies: list[Company]) -> list[CompanyOut]:
    roles = dict(
        db.execute(
            select(JobRole.company_id, func.count()).where(JobRole.is_active.is_(True)).group_by(JobRole.company_id)
        ).all()
    )
    roles_total = dict(db.execute(select(JobRole.company_id, func.count()).group_by(JobRole.company_id)).all())
    documents = dict(db.execute(select(Document.company_id, func.count()).group_by(Document.company_id)).all())
    cb_interviews = table("cb_interviews", column("cb_company_id"))
    interviews = dict(
        db.execute(
            select(cb_interviews.c.cb_company_id, func.count()).group_by(cb_interviews.c.cb_company_id)
        ).all()
    )
    by_company: dict[uuid.UUID, dict[QuestionStatus, int]] = {}
    for company_id, question_status, n in db.execute(
        select(Question.company_id, Question.status, func.count()).group_by(Question.company_id, Question.status)
    ):
        by_company.setdefault(company_id, {})[question_status] = n

    out = []
    for c in companies:
        counts = by_company.get(c.id, {})
        out.append(
            CompanyOut(
                id=c.id,
                name=c.name,
                slug=c.slug,
                is_active=c.is_active,
                roles=roles.get(c.id, 0),
                roles_total=roles_total.get(c.id, 0),
                documents=documents.get(c.id, 0),
                interviews=interviews.get(c.id, 0),
                created_at=c.created_at.isoformat() if getattr(c, "created_at", None) else None,
                questions_total=sum(counts.values()),
                questions_approved=counts.get(QuestionStatus.APPROVED, 0),
                questions_pending=counts.get(QuestionStatus.PENDING, 0),
            )
        )
    return out


@router.get("", response_model=list[CompanyOut])
def get_companies(active_only: bool = False, db: Session = Depends(get_db)):
    return _to_out(db, list_companies(db, active_only))


@router.post("", response_model=CompanyOut, status_code=201)
def create_company(body: CompanyCreate, db: Session = Depends(get_db)):
    try:
        company, created = get_or_create_company(db, body.name)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    if not created:
        db.rollback()
        raise HTTPException(status_code=409, detail=f"A company named {company.name} already exists. Use a different name.")
    try:
        db.commit()
    except IntegrityError:
        # Two admins added the same name at the same moment: the database unique key stops the second one.
        db.rollback()
        raise HTTPException(status_code=409, detail="A company with this name already exists. Use a different name.")
    return _to_out(db, [company])[0]


@router.patch("/{company_id}", response_model=CompanyOut)
def update_company(company_id: uuid.UUID, body: CompanyUpdate, db: Session = Depends(get_db)):
    company = db.get(Company, company_id)
    if company is None:
        raise HTTPException(status_code=404, detail="Company not found")
    if body.name is not None:
        clean = " ".join(body.name.split())
        try:
            slug = slugify(clean)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        clash = db.scalar(
            select(Company).where(Company.id != company.id, or_(Company.slug == slug, func.lower(Company.name) == clean.lower()))
        )
        if clash is not None:
            raise HTTPException(status_code=409, detail=f"Another company is already called {clash.name}")
        company.name = clean
        company.slug = slug
    if body.is_active is not None:
        company.is_active = body.is_active
    db.commit()
    return _to_out(db, [company])[0]


@router.delete("/{company_id}")
def remove_company(company_id: uuid.UUID, confirm_name: str = "", db: Session = Depends(get_db)):
    """Deletes the company and everything that belongs to it. The company name must be sent as confirm_name."""
    company = db.get(Company, company_id)
    if company is None:
        raise HTTPException(status_code=404, detail="Company not found")
    if " ".join(confirm_name.split()).casefold() != company.name.casefold():
        raise HTTPException(status_code=400, detail="Type the exact company name to confirm the delete.")
    name, paths = company.name, company_pdf_paths(db, company)
    counts = delete_company(db, company)
    db.commit()
    counts["files"] = remove_company_files(paths, name)
    return {"deleted": name, **counts}

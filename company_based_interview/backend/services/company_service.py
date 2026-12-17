"""Companies: every company has its own roles and its own question bank."""
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models.question_bank import Company


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    if not slug:
        raise ValueError("Company name must contain letters or digits.")
    return slug[:60]


def get_or_create_company(db: Session, name: str) -> tuple[Company, bool]:
    """Returns (company, created). The caller commits."""
    clean = " ".join(name.split())
    if not clean:
        raise ValueError("Company name is required.")
    slug = slugify(clean)
    company = db.scalar(select(Company).where(Company.slug == slug))
    if company is not None:
        return company, False
    company = Company(name=clean, slug=slug, is_active=True)
    db.add(company)
    db.flush()
    return company, True


def list_companies(db: Session, active_only: bool = True) -> list[Company]:
    stmt = select(Company).order_by(Company.name)
    if active_only:
        stmt = stmt.where(Company.is_active.is_(True))
    return list(db.scalars(stmt))

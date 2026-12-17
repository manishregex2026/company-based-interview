from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

import backend.models  # noqa: F401
from backend.database.session import SessionLocal
from backend.models import JobRole, Level, PackageConfig

DEFAULT_ROLES = [
    ("Backend Developer", "APIs, databases, server-side logic"),
    ("Frontend Developer", "UI, browser, JavaScript frameworks"),
    ("Full Stack Developer", "Frontend and backend both"),
    ("Data Analyst", "SQL, analytics, dashboards"),
    ("AI/ML Engineer", "Machine learning and LLM applications"),
]

# name, min LPA, max LPA, level, easy%, medium%, hard%
DEFAULT_PACKAGES = [
    ("Junior (0-6 LPA)", "0", "6", Level.JUNIOR, 70, 30, 0),
    ("Mid (6-15 LPA)", "6", "15", Level.MID, 30, 50, 20),
    ("Senior (15+ LPA)", "15", "1000", Level.SENIOR, 10, 40, 50),
]


def seed(db: Session) -> None:
    for name, description in DEFAULT_ROLES:
        if not db.scalar(select(JobRole).where(JobRole.name == name)):
            db.add(JobRole(name=name, description=description))

    for name, lo, hi, level, easy, medium, hard in DEFAULT_PACKAGES:
        if not db.scalar(select(PackageConfig).where(PackageConfig.name == name)):
            db.add(
                PackageConfig(
                    name=name,
                    min_package_lpa=Decimal(lo),
                    max_package_lpa=Decimal(hi),
                    level=level,
                    easy_pct=easy,
                    medium_pct=medium,
                    hard_pct=hard,
                )
            )
    db.commit()


if __name__ == "__main__":
    with SessionLocal() as session:
        seed(session)
    print("Seed done.")
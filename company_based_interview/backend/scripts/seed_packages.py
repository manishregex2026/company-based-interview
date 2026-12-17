"""Builds package tiers from the PDF's CTC band mapping (9-15 / 15-25 / 25+ LPA).
Replaces the existing package_configs with the new tiers (the FK from interview_configs is SET NULL, so this is safe).

    uv run python -m backend.scripts.seed_packages
"""
from decimal import Decimal

from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import Session

from backend.core.config import Settings
from backend.models.enums import Level
from backend.models.interview_setup import PackageConfig

TIERS = [
    # name, min, max (max exclusive), level, easy, medium, hard
    ("Entry (below 15 LPA)", "0", "15", Level.JUNIOR, 70, 30, 0),
    ("Standard (15 to 25 LPA)", "15", "25", Level.MID, 50, 40, 10),
    ("Stretch (25 LPA and above)", "25", "200", Level.SENIOR, 30, 40, 30),
]


def main() -> None:
    engine = create_engine(Settings().DATABASE_URL)
    with Session(engine) as db:
        db.execute(delete(PackageConfig))
        for name, lo, hi, level, e, m, h in TIERS:
            db.add(PackageConfig(
                name=name, min_package_lpa=Decimal(lo), max_package_lpa=Decimal(hi),
                level=level, easy_pct=e, medium_pct=m, hard_pct=h, is_active=True,
            ))
        db.commit()
        for c in db.scalars(select(PackageConfig).order_by(PackageConfig.min_package_lpa)):
            print(f"{c.name:30s} {c.min_package_lpa}-{c.max_package_lpa} LPA  {c.level.value:7s} "
                  f"{c.easy_pct}/{c.medium_pct}/{c.hard_pct}")


if __name__ == "__main__":
    main()

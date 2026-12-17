"""Adds interview_configs.levels (the question levels resolved from the package). Safe to repeat.

Run:  uv run python -m backend.scripts.migrate_config_levels
"""
from sqlalchemy import create_engine, text

from backend.core.config import settings


def main() -> None:
    engine = create_engine(settings.DATABASE_URL)
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE interview_configs ADD COLUMN IF NOT EXISTS levels varchar(20)"))
    print("interview_configs.levels is ready.")


if __name__ == "__main__":
    main()

"""Adds questions.level (1..6, nullable). Safe to run more than once.

Run:  uv run python -m backend.scripts.migrate_levels
"""
from sqlalchemy import create_engine, text

from backend.core.config import settings

STATEMENTS = [
    "ALTER TABLE questions ADD COLUMN IF NOT EXISTS level integer",
    """
    DO $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_questions_level_range') THEN
            ALTER TABLE questions
                ADD CONSTRAINT ck_questions_level_range CHECK (level IS NULL OR level BETWEEN 1 AND 6);
        END IF;
    END
    $$
    """,
]


def main() -> None:
    engine = create_engine(settings.DATABASE_URL)
    with engine.begin() as conn:
        for statement in STATEMENTS:
            conn.execute(text(statement))
        missing = conn.execute(text("SELECT count(*) FROM questions WHERE level IS NULL")).scalar_one()
    print(f"questions.level is ready. Questions without a level: {missing}")


if __name__ == "__main__":
    main()

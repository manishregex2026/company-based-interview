"""One-time database change: questions.difficulty becomes text holding L1..L6 (was easy/medium/hard).

Runs at every start and does nothing once the column has been converted. Existing rows get "L" + their level;
rows without a level get no difficulty.
"""
import logging

from sqlalchemy import inspect, text

from backend.database.session import engine

log = logging.getLogger(__name__)


def migrate_difficulty_to_level() -> None:
    try:
        if not inspect(engine).has_table("questions"):
            return  # fresh database: create_all builds the new layout
        with engine.begin() as conn:
            kind = conn.execute(text(
                "SELECT data_type FROM information_schema.columns "
                "WHERE table_name = 'questions' AND column_name = 'difficulty'"
            )).scalar()
            if kind != "USER-DEFINED":
                return
            conn.execute(text("ALTER TABLE questions ALTER COLUMN difficulty DROP NOT NULL"))
            conn.execute(text(
                "ALTER TABLE questions ALTER COLUMN difficulty TYPE varchar(10) "
                "USING (CASE WHEN level IS NOT NULL THEN 'L' || level::text ELSE NULL END)"
            ))
        log.info("questions.difficulty now stores L1..L6")
        try:
            with engine.begin() as conn:
                conn.execute(text("DROP TYPE IF EXISTS difficulty"))
        except Exception:
            log.info("The old difficulty type is still used elsewhere and was kept")
    except Exception:
        log.exception("Could not convert questions.difficulty to L1..L6")

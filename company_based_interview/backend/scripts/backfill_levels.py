"""Assigns a level (L1..L6) to questions that have none, using the LLM.

Run:
    uv run python -m backend.scripts.backfill_levels --company "Microsoft"           (preview only)
    uv run python -m backend.scripts.backfill_levels --company "Microsoft" --apply   (save)

Applying also sets difficulty from the level: L1-L2 easy, L3-L4 medium, L5-L6 hard.
"""
import argparse
from collections import Counter

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from backend.core.config import settings
from backend.models.enums import Difficulty
from backend.models.question_bank import Company, Question
from backend.services.level_classifier import classify_levels
from backend.services.level_service import MAX_LEVEL, MIN_LEVEL, level_to_difficulty


def main(company_name: str | None, apply: bool) -> None:
    engine = create_engine(settings.DATABASE_URL)
    with Session(engine) as db:
        stmt = select(Question).where(Question.level.is_(None)).order_by(Question.created_at)
        if company_name:
            company = db.scalar(select(Company).where(func.lower(Company.name) == company_name.strip().lower()))
            if company is None:
                raise SystemExit(f"Company not found: {company_name}")
            stmt = stmt.where(Question.company_id == company.id)
        questions = list(db.scalars(stmt))
        if not questions:
            print("Nothing to do: every question already has a level.")
            return

        print(f"Classifying {len(questions)} question(s) with the LLM...")
        results = classify_levels(
            [{"text": q.question_text, "domain": q.domain, "difficulty": ""} for q in questions]
        )

        by_level = Counter(level for level, by_llm in results if by_llm)
        fallbacks = sum(1 for _, by_llm in results if not by_llm)

        print("")
        print("Levels:")
        for level in range(MIN_LEVEL, MAX_LEVEL + 1):
            print(f"  L{level}: {by_level.get(level, 0)}")
        if fallbacks:
            print(f"Note: {fallbacks} question(s) could not be classified and stay without a level.")

        if not apply:
            print("")
            print("Preview only, nothing was saved. Run again with --apply to save.")
            return

        saved = 0
        for q, (level, by_llm) in zip(questions, results):
            if not by_llm:
                continue
            q.level = level
            q.difficulty = f"L{level}"
            saved += 1
        db.commit()
        print("")
        print(f"Saved levels for {saved} question(s).")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Assign L1..L6 to questions without a level.")
    parser.add_argument("--company", help="only this company (name)")
    parser.add_argument("--apply", action="store_true", help="save the result")
    args = parser.parse_args()
    main(args.company, args.apply)

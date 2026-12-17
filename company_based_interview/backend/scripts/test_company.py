"""Company isolation checks against the real database. Everything is rolled back, nothing is saved.

Run:  uv run python -m backend.scripts.test_company
"""
from sqlalchemy import create_engine, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.core.config import settings
from backend.models.enums import Difficulty
from backend.models.question_bank import Company, JobRole, Question
from backend.services.company_service import get_or_create_company, slugify
from backend.services.table_parser import question_hash

TEXT = "What is the difference between a clustered and a non clustered index"


def make_question(company_id) -> Question:
    return Question(company_id=company_id, question_text=TEXT, difficulty=Difficulty.EASY, text_hash=question_hash(TEXT))


def make_role(company_id, name: str, code: str) -> JobRole:
    return JobRole(company_id=company_id, name=name, code=code, is_active=True)


def main() -> None:
    engine = create_engine(settings.DATABASE_URL)
    with Session(engine) as db:
        companies_before = db.scalar(select(func.count()).select_from(Company))

        assert slugify("  Tata Consultancy  Services! ") == "tata-consultancy-services"
        first, created = get_or_create_company(db, "Test Company One")
        again, created_again = get_or_create_company(db, "  test   company one ")
        second, _ = get_or_create_company(db, "Test Company Two")
        assert created and not created_again and first.id == again.id and first.id != second.id
        print("PASS 1: companies are created once, names are normalised")

        db.add_all([make_role(first.id, "Data Engineer", "DE"), make_role(second.id, "Data Engineer", "DE")])
        db.add_all([make_question(first.id), make_question(second.id)])
        db.flush()
        print("PASS 2: same role name, role code and question text are allowed in different companies")

        duplicates = [
            ("question", lambda: make_question(first.id)),
            ("role name", lambda: make_role(first.id, "Data Engineer", "DE2")),
            ("role code", lambda: make_role(first.id, "Other Role", "DE")),
        ]
        for label, build in duplicates:
            try:
                with db.begin_nested():
                    db.add(build())
                    db.flush()
            except IntegrityError:
                continue
            raise AssertionError(f"a duplicate {label} inside one company must be rejected")
        print("PASS 3: duplicates inside one company are rejected")

        per_company = db.scalar(select(func.count()).select_from(Question).where(Question.company_id == first.id))
        assert per_company == 1, per_company
        print("PASS 4: each company sees only its own questions")

        db.rollback()
        assert db.scalar(select(func.count()).select_from(Company)) == companies_before
        print("PASS 5: test data rolled back")

    print("ALL CHECKS PASSED")


if __name__ == "__main__":
    main()

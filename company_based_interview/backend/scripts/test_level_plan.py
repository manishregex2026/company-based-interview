"""Level-based planning checks against the real database (read only).

Run:  uv run python -m backend.scripts.test_level_plan
"""
from decimal import Decimal

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from backend.core.config import settings
from backend.models.enums import QuestionStatus
from backend.models.question_bank import JobRole, Question, question_job_roles
from backend.services.level_service import levels_for_range
from backend.services.package_service import Mix, build_preview
from backend.services.selection_service import build_plan


def main() -> None:
    engine = create_engine(settings.DATABASE_URL)
    with Session(engine) as db:
        found = db.execute(
            select(JobRole, func.count())
            .join(question_job_roles, question_job_roles.c.job_role_id == JobRole.id)
            .join(Question, Question.id == question_job_roles.c.question_id)
            .where(JobRole.is_active.is_(True), Question.status == QuestionStatus.APPROVED)
            .group_by(JobRole.id)
            .order_by(func.count().desc())
            .limit(1)
        ).first()
        if found is None:
            raise SystemExit("No role with approved questions.")
        role, approved = found
        no_level = db.scalar(
            select(func.count()).select_from(Question).where(
                Question.status == QuestionStatus.APPROVED, Question.level.is_(None)
            )
        )
        print(f"Role: {role.name}, approved questions = {approved}, approved without a level = {no_level}")

        preview = build_preview(db, role, Decimal("40"), Decimal("2"), 7)
        if role.ctc_min_lpa is not None and role.ctc_max_lpa is not None:
            expected = levels_for_range(role.ctc_min_lpa, role.ctc_max_lpa)
        else:
            expected = levels_for_range(40, 40)
        assert preview.levels == expected, (preview.levels, expected)
        print(f"PASS 1: preview levels {['L%d' % n for n in preview.levels]} come from the role offer range")

        mix = Mix(preview.final_mix.easy, preview.final_mix.medium, preview.final_mix.hard)
        n = min(6, approved)
        plan = build_plan(db, role.id, 6, mix, 11, levels=[1, 3])
        ids = [i.question_id for i in plan.items]
        assert len(plan.items) == n and len(set(ids)) == n, (len(plan.items), n)
        assert [i.order for i in plan.items] == list(range(1, n + 1))
        print(f"PASS 2: levels [1, 3] gives {n} unique questions, numbered in order")

        found_levels = [i.level for i in plan.items]
        assert found_levels == sorted(found_levels), found_levels
        print(f"PASS 3: level rises through the interview {found_levels}")

        again = build_plan(db, role.id, 6, mix, 11, levels=[1, 3])
        assert [i.question_id for i in again.items] == ids
        print("PASS 4: same seed gives the same plan")

        want = min(5, approved)
        top = db.scalar(
            select(func.count())
            .select_from(Question)
            .join(question_job_roles, question_job_roles.c.question_id == Question.id)
            .where(
                question_job_roles.c.job_role_id == role.id,
                Question.status == QuestionStatus.APPROVED,
                Question.level == 6,
            )
        )
        high = build_plan(db, role.id, 5, mix, 3, levels=[6])
        assert len(high.items) == want
        if top >= want:
            assert all(i.level == 6 for i in high.items)
        else:
            assert high.notes, "a short L6 pool must be filled from a nearer level and say so"
        print(f"PASS 5: L6 only (pool has {top}) gives {want} questions, notes: {high.notes}")

    print("ALL CHECKS PASSED")


if __name__ == "__main__":
    main()

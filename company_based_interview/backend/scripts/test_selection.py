"""Checks for the selection engine. Run:  uv run python -m backend.scripts.test_selection"""
import sys

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.core.config import Settings
from backend.models.enums import Difficulty
from backend.models.question_bank import JobRole
from backend.services.package_service import Mix
from backend.services.selection_service import build_plan, load_pool


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    engine = create_engine(Settings().DATABASE_URL)
    with Session(engine) as db:
        role = db.scalar(select(JobRole).where(JobRole.code == "DATA_ENGINEER"))
        pool = load_pool(db, role.id)
        pool_ids = {q.id for qs in pool.values() for q in qs}
        print(f"Role: {role.name}, approved pool = {len(pool_ids)} "
              f"({', '.join(f'{d.value}={len(pool[d])}' for d in pool)})")
        mix_mid = Mix(50, 40, 10)

        order_set, first_set = set(), set()
        for seed in range(1, 301):
            plan = build_plan(db, role.id, 7, mix_mid, seed)
            ids = [i.question_id for i in plan.items]
            assert len(ids) == 7, f"seed {seed}: {len(ids)} questions"
            assert len(set(ids)) == 7, f"seed {seed}: duplicate question"
            assert set(ids) <= pool_ids, f"seed {seed}: question outside the role"
            order_set.add(tuple(ids))
            first_set.add(ids[0])
        print("PASS 1: 300 seeds - size 7, no duplicates, every question belongs to the role")

        a = [i.question_id for i in build_plan(db, role.id, 7, mix_mid, 42).items]
        b = [i.question_id for i in build_plan(db, role.id, 7, mix_mid, 42).items]
        assert a == b, "plan changed for the same seed"
        assert len(order_set) > 50, f"low variety: only {len(order_set)} distinct plans"
        print(f"PASS 2: same seed deterministic, 300 seeds gave {len(order_set)} distinct plans, "
              f"{len(first_set)} distinct first questions")

        full = build_plan(db, role.id, 14, Mix(30, 40, 30), 7)
        assert {i.question_id for i in full.items} == pool_ids and len(full.items) == len(pool_ids)
        print("PASS 3: asking for 14 returns the whole pool, each question exactly once")

        big = build_plan(db, role.id, 100, mix_mid, 1)
        assert len(big.items) == len(pool_ids)
        print(f"PASS 4: asking for 100 returns {len(big.items)} (pool limit)")

        short = build_plan(db, role.id, 10, Mix(30, 40, 30), 1)
        assert short.actual.hard == len(pool[Difficulty.HARD]) and short.notes, "fallback note missing"
        print(f"PASS 5: hard questions short -> requested={short.requested.model_dump()} "
              f"actual={short.actual.model_dump()}")
        print("        note:", short.notes[0])

        # 6. ramp order: easy -> medium -> hard
        rank = {"easy": 0, "medium": 1, "hard": 2}
        ranks = [rank[i.difficulty.value] for i in build_plan(db, role.id, 10, Mix(30, 40, 30), 5).items]
        assert ranks == sorted(ranks), "ramp order broken"
        print("PASS 6: difficulty rises from easy to hard")

        print("\nSample plan (seed 42, 7 questions):")
        for item in build_plan(db, role.id, 7, mix_mid, 42).items:
            print(f"  {item.order}. [{item.difficulty.value:6s}] [{item.domain}] {item.question_text}")


if __name__ == "__main__":
    main()

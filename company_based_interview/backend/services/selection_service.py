"""Picks the questions for an interview: role pool -> seeded shuffle -> mix counts -> fallback -> ramp order.
No LLM involved. Same seed = same plan (resume / replay)."""
import random
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models.enums import Difficulty, QuestionStatus
from backend.models.question_bank import Question, question_job_roles
from backend.schemas.plan import PlanItem, PlanOut
from backend.services.level_service import (
    MAX_LEVEL,
    MIN_LEVEL,
    choose_by_levels,
    level_to_difficulty,
)
from backend.services.package_service import Mix, mix_to_counts

RAMP_ORDER = (Difficulty.EASY, Difficulty.MEDIUM, Difficulty.HARD)
FALLBACK = {
    Difficulty.HARD: (Difficulty.MEDIUM, Difficulty.EASY),
    Difficulty.MEDIUM: (Difficulty.EASY, Difficulty.HARD),
    Difficulty.EASY: (Difficulty.MEDIUM, Difficulty.HARD),
}


def load_pool(db: Session, role_id: uuid.UUID) -> dict[Difficulty, list[Question]]:
    rows = db.scalars(
        select(Question)
        .join(question_job_roles, question_job_roles.c.question_id == Question.id)
        .where(question_job_roles.c.job_role_id == role_id, Question.status == QuestionStatus.APPROVED)
        .order_by(Question.id)
    ).all()
    pool: dict[Difficulty, list[Question]] = {d: [] for d in RAMP_ORDER}
    for q in rows:
        if q.level is None:
            continue
        pool[Difficulty(level_to_difficulty(q.level))].append(q)
    return pool


def build_plan(
    db: Session, role_id: uuid.UUID, num_questions: int, mix: Mix, seed: int, levels: list[int] | None = None
) -> PlanOut:
    """Without levels the difficulty mix decides. With levels (L1..L6) the package levels decide."""
    if levels:
        return _build_level_plan(db, role_id, num_questions, levels, seed)
    pool = load_pool(db, role_id)
    rng = random.Random(seed)
    for d in RAMP_ORDER:
        rng.shuffle(pool[d])

    total = sum(len(v) for v in pool.values())
    n = min(num_questions, total)
    want = mix_to_counts(n, mix)
    wanted = {Difficulty.EASY: want.easy, Difficulty.MEDIUM: want.medium, Difficulty.HARD: want.hard}

    chosen = {d: pool[d][:wanted[d]] for d in RAMP_ORDER}
    spare = {d: pool[d][wanted[d]:] for d in RAMP_ORDER}

    notes: list[str] = []
    for d in (Difficulty.HARD, Difficulty.MEDIUM, Difficulty.EASY):
        short = wanted[d] - len(chosen[d])
        for alt in FALLBACK[d]:
            if short <= 0:
                break
            take = spare[alt][:short]
            if take:
                spare[alt] = spare[alt][len(take):]
                chosen[alt] = chosen[alt] + take
                short -= len(take)
                notes.append(f"{d.value}: {len(take)} question(s) short, filled from {alt.value}.")

    items: list[PlanItem] = []
    for d in RAMP_ORDER:
        for q in chosen[d]:
            items.append(PlanItem(
                order=len(items) + 1, question_id=q.id, question_text=q.question_text,
                difficulty=q.difficulty, domain=q.domain, round=q.round,
            ))

    actual = Mix(*(len(chosen[d]) for d in RAMP_ORDER))
    return PlanOut(
        role_id=role_id, seed=seed, requested=want.out(), actual=actual.out(), items=items, notes=notes
    )


def next_planned(plan: PlanOut, asked: set[uuid.UUID]) -> PlanItem | None:
    """The first planned question that has not been asked yet. None = no questions left."""
    return next((item for item in plan.items if item.question_id not in asked), None)


def _mix_by_difficulty(counts: dict[int, int]) -> Mix:
    out = {"easy": 0, "medium": 0, "hard": 0}
    for level, n in counts.items():
        out[level_to_difficulty(level)] += n
    return Mix(out["easy"], out["medium"], out["hard"])


def _build_level_plan(db: Session, role_id: uuid.UUID, num_questions: int, levels: list[int], seed: int) -> PlanOut:
    rows = db.scalars(
        select(Question)
        .join(question_job_roles, question_job_roles.c.question_id == Question.id)
        .where(question_job_roles.c.job_role_id == role_id, Question.status == QuestionStatus.APPROVED)
        .order_by(Question.id)
    ).all()
    pool: dict[int, list[Question]] = {level: [] for level in range(MIN_LEVEL, MAX_LEVEL + 1)}
    for q in rows:
        if q.level is None:
            continue  # no level: never guess one, the question is not used by level-based interviews
        pool[q.level].append(q)

    rng = random.Random(seed)
    for level in sorted(pool):
        rng.shuffle(pool[level])

    selected_total = sum(len(pool[lv]) for lv in set(levels))
    if selected_total and num_questions >= selected_total:
        count = selected_total
    else:
        count = min(num_questions, sum(len(v) for v in pool.values()))
    chosen, wanted, notes = choose_by_levels(pool, count, levels)

    items: list[PlanItem] = []
    # Interleave the levels (L1, L2, L3, L1, L2, L3, ...) so a timed interview reaches every selected level.
    columns = [(lv, chosen[lv]) for lv in sorted(chosen) if chosen[lv]]
    longest = max((len(v) for _, v in columns), default=0)
    for i in range(longest):
        for level, qs in columns:
            if i >= len(qs):
                continue
            q = qs[i]
            items.append(PlanItem(
                order=len(items) + 1, question_id=q.id, question_text=q.question_text,
                difficulty=q.difficulty, level=level, domain=q.domain, round=q.round,
            ))

    actual = _mix_by_difficulty({level: len(v) for level, v in chosen.items()})
    return PlanOut(
        role_id=role_id, seed=seed, requested=_mix_by_difficulty(wanted).out(), actual=actual.out(),
        items=items, notes=notes,
    )

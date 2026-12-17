"""Resolves package -> level -> difficulty mix (pure logic plus one DB query). No LLM."""
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.models.enums import Difficulty, QuestionStatus
from backend.models.interview_setup import PackageConfig
from backend.models.question_bank import JobRole, Question, question_job_roles
from backend.schemas.package import MixOut, PreviewResponse
from backend.services.level_resolver import resolve_levels
from backend.services.level_service import level_to_difficulty, levels_for_range, split_counts

SHIFT_POINTS_PER_STEP = 10
# Difficulty is decided by the package only. Set to True to shift the mix by experience again.
EXPERIENCE_AFFECTS_DIFFICULTY = False


@dataclass
class Mix:
    easy: int
    medium: int
    hard: int

    def out(self) -> MixOut:
        return MixOut(easy=self.easy, medium=self.medium, hard=self.hard)


def experience_steps(years: Decimal) -> int:
    """2+ years = +1 step, 4+ years = +2 steps. Freshers (0-2 years) get no shift."""
    if years >= 4:
        return 2
    if years >= 2:
        return 1
    return 0


def shift_mix(mix: Mix, steps: int) -> Mix:
    """Each step moves 10 points from easy to hard, never more than the easy share."""
    take = min(mix.easy, SHIFT_POINTS_PER_STEP * steps)
    return Mix(easy=mix.easy - take, medium=mix.medium, hard=mix.hard + take)


def mix_to_counts(total: int, mix: Mix) -> Mix:
    """Converts percentages to counts (largest remainder); the sum always equals the total."""
    raw = [total * mix.easy / 100, total * mix.medium / 100, total * mix.hard / 100]
    counts = [int(x) for x in raw]
    leftover = total - sum(counts)
    order = sorted(range(3), key=lambda i: (raw[i] - counts[i], i), reverse=True)
    for i in order[:leftover]:
        counts[i] += 1
    return Mix(*counts)


def clamp_to_role(expected: Decimal, role: JobRole) -> Decimal:
    return expected  # the candidate decides the package, a role has no offer range


def levels_for_role(
    role: JobRole, target: Decimal, package_range: tuple[Decimal, Decimal] | None = None
) -> list[int]:
    """Levels from the package range the candidate chose, kept inside the role's offer range.

    No chosen range: the role's offer range decides. No offer range either: the single package decides.
    """
    if package_range is not None:
        return levels_for_range(package_range[0], package_range[1])
    return levels_for_range(target, target)


def level_mix(levels: list[int]) -> Mix:
    """Percent per difficulty implied by an even split across the levels."""
    out = {"easy": 0, "medium": 0, "hard": 0}
    for level, pct in split_counts(100, levels).items():
        out[level_to_difficulty(level)] += pct
    return Mix(out["easy"], out["medium"], out["hard"])


def find_package(db: Session, lpa: Decimal) -> PackageConfig | None:
    configs = list(db.scalars(
        select(PackageConfig).where(PackageConfig.is_active.is_(True)).order_by(PackageConfig.min_package_lpa)
    ))
    for c in configs:
        if c.min_package_lpa <= lpa < c.max_package_lpa:
            return c
    if not configs:
        return None
    return configs[-1] if lpa >= configs[-1].max_package_lpa else configs[0]


def approved_pool(db: Session, role_id) -> Mix:
    """Approved questions of a role that have a level, counted per band (L1-L2 easy, L3-L4 medium, L5-L6 hard)."""
    rows = db.execute(
        select(Question.level, func.count())
        .join(question_job_roles, question_job_roles.c.question_id == Question.id)
        .where(
            question_job_roles.c.job_role_id == role_id,
            Question.status == QuestionStatus.APPROVED,
            Question.level.is_not(None),
        )
        .group_by(Question.level)
    ).all()
    out = {"easy": 0, "medium": 0, "hard": 0}
    for level, n in rows:
        out[level_to_difficulty(level)] += n
    return Mix(out["easy"], out["medium"], out["hard"])


def build_preview(
    db: Session, role: JobRole, expected: Decimal | None, years: Decimal | None, requested: int,
    package_range: tuple[Decimal, Decimal] | None = None,
) -> PreviewResponse:
    notes: list[str] = []
    candidate_range = package_range or ((expected, expected) if expected is not None else None)
    resolution = resolve_levels(role, candidate_range, years)  # raises LookupError when nothing decides
    target, expected, years = resolution.target_lpa, resolution.expected_lpa, resolution.experience_years
    notes.append(resolution.note)

    package = find_package(db, target)
    if package is None:
        raise LookupError("No active package config found")

    levels = resolution.levels
    base = level_mix(levels)
    notes.append("Question levels used: " + ", ".join(f"L{n}" for n in levels) + ".")
    steps = experience_steps(years) if EXPERIENCE_AFFECTS_DIFFICULTY else 0
    final = shift_mix(base, steps)

    pool = approved_pool(db, role.id)
    max_q = pool.easy + pool.medium + pool.hard
    effective = min(requested, max_q)
    if effective < requested:
        notes.append(f"This role has only {max_q} approved questions, so the interview will have {effective} questions.")

    counts = mix_to_counts(effective, final)
    for name in ("easy", "medium", "hard"):
        if getattr(counts, name) > getattr(pool, name):
            notes.append(
                f"{name}: {getattr(counts, name)} needed, but only {getattr(pool, name)} approved, "
                "the rest will be filled from the nearest difficulty."
            )

    return PreviewResponse(
        role=role.name,
        role_ctc_min_lpa=float(role.ctc_min_lpa) if role.ctc_min_lpa is not None else None,
        role_ctc_max_lpa=float(role.ctc_max_lpa) if role.ctc_max_lpa is not None else None,
        expected_package_lpa=float(expected),
        target_package_lpa=float(target),
        package=package.name,
        level=package.level,
        base_mix=base.out(),
        experience_shift_steps=steps,
        final_mix=final.out(),
        requested_questions=requested,
        effective_questions=effective,
        target_counts=counts.out(),
        approved_pool=pool.out(),
        max_questions=max_q,
        notes=notes,
        levels=levels,
        level_source=resolution.source,
        resolved_experience_years=float(years),
    )

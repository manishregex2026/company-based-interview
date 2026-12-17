"""Package -> question levels (L1..L6). Pure logic: no database, no LLM.

Each level owns a half-open package band [min, max) in LPA:
    L1 3-5, L2 5-10, L3 10-15, L4 15-20, L5 20-25, L6 25-30
An offer range uses every level whose band it overlaps. Below the lowest band only L1 is used,
and at or above the highest band only L6 is used.
"""
from decimal import Decimal

LEVEL_BANDS: tuple[tuple[int, Decimal, Decimal], ...] = (
    (1, Decimal("3"), Decimal("5")),
    (2, Decimal("5"), Decimal("10")),
    (3, Decimal("10"), Decimal("15")),
    (4, Decimal("15"), Decimal("20")),
    (5, Decimal("20"), Decimal("25")),
    (6, Decimal("25"), Decimal("30")),
)
MIN_LEVEL = LEVEL_BANDS[0][0]
MAX_LEVEL = LEVEL_BANDS[-1][0]


def levels_for_range(low: Decimal | float | int, high: Decimal | float | int) -> list[int]:
    """Levels covered by an offered package range, lowest first."""
    lo, hi = Decimal(str(low)), Decimal(str(high))
    if hi < lo:
        lo, hi = hi, lo
    floor, ceiling = LEVEL_BANDS[0][1], LEVEL_BANDS[-1][2]
    if hi <= floor:
        return [MIN_LEVEL]
    if lo >= ceiling:
        return [MAX_LEVEL]
    if lo == hi:
        return [level for level, b_lo, b_hi in LEVEL_BANDS if b_lo <= lo < b_hi] or [MIN_LEVEL]
    return [level for level, b_lo, b_hi in LEVEL_BANDS if b_lo < hi and lo < b_hi]


def level_to_difficulty(level: int) -> str:
    """L1-L2 easy, L3-L4 medium, L5-L6 hard. Matches the Difficulty enum values."""
    if level <= 2:
        return "easy"
    if level <= 4:
        return "medium"
    return "hard"


def split_counts(total: int, levels: list[int]) -> dict[int, int]:
    """Splits the question count evenly across levels (largest remainder, lower level wins ties)."""
    if not levels:
        raise ValueError("levels must not be empty")
    base, extra = divmod(total, len(levels))
    counts = {level: base for level in levels}
    for level in sorted(levels)[:extra]:
        counts[level] += 1
    return counts


def fallback_order(level: int) -> list[int]:
    """Other levels, nearest first (the lower level wins a tie)."""
    others = [lv for lv in range(MIN_LEVEL, MAX_LEVEL + 1) if lv != level]
    return sorted(others, key=lambda lv: (abs(lv - level), lv))


def choose_by_levels(pool: dict[int, list], count: int, levels: list[int]) -> tuple[dict[int, list], dict[int, int], list[str]]:
    """Takes `count` items from a pool split evenly across `levels`; a short level borrows from the nearest level.

    The lists in `pool` must already be shuffled. `count` must not exceed the pool size.
    Returns (chosen per level, wanted per level, notes).
    """
    wanted = split_counts(count, sorted(set(levels)))
    all_levels = range(MIN_LEVEL, MAX_LEVEL + 1)
    chosen = {lv: list(pool.get(lv, []))[: wanted.get(lv, 0)] for lv in all_levels}
    spare = {lv: list(pool.get(lv, []))[wanted.get(lv, 0):] for lv in all_levels}

    notes: list[str] = []
    for lv in sorted(wanted, reverse=True):
        short = wanted[lv] - len(chosen[lv])
        for alt in fallback_order(lv):
            if short <= 0:
                break
            take = spare[alt][:short]
            if take:
                spare[alt] = spare[alt][len(take):]
                chosen[alt] = chosen[alt] + take
                short -= len(take)
                notes.append(f"L{lv}: {len(take)} question(s) short, filled from L{alt}.")
    return chosen, wanted, notes

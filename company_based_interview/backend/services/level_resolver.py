"""Which source decides the question levels: company package, company experience, or the candidate. No DB, no LLM."""
import re
from dataclasses import dataclass
from decimal import Decimal

from backend.services.level_service import LEVEL_BANDS, MAX_LEVEL, MIN_LEVEL, levels_for_range

# level, from years (inclusive), to years (exclusive, None = no upper limit)
EXPERIENCE_BANDS: tuple[tuple[int, Decimal, Decimal | None], ...] = (
    (1, Decimal("0"), Decimal("2")),
    (2, Decimal("2"), Decimal("4")),
    (3, Decimal("4"), Decimal("6")),
    (4, Decimal("6"), Decimal("9")),
    (5, Decimal("9"), Decimal("12")),
    (6, Decimal("12"), None),
)
OPEN_ENDED_SPAN_YEARS = Decimal("2")  # "3+ years" is read as 3 to 5 years

_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")


@dataclass
class Resolution:
    levels: list[int]
    source: str  # company_package, company_experience, candidate_package, candidate_experience, candidate_both
    note: str
    target_lpa: Decimal
    expected_lpa: Decimal
    experience_years: Decimal


def parse_experience(text: str | None) -> tuple[Decimal, Decimal | None] | None:
    """Reads "0-2 years", "3+ years", "5 years" or "fresher". Returns (low, high) where high None means open ended."""
    if not text:
        return None
    numbers = [Decimal(n) for n in _NUMBER_RE.findall(text)]
    lowered = text.lower()
    if not numbers:
        return (Decimal("0"), Decimal("1")) if "fresher" in lowered else None
    if len(numbers) >= 2:
        lo, hi = numbers[0], numbers[1]
        return (lo, hi) if lo <= hi else (hi, lo)
    n = numbers[0]
    if "+" in text or any(w in lowered for w in ("above", "more", "minimum", "at least")):
        return n, None
    return n, n


def role_experience_years(role) -> tuple[Decimal, Decimal | None] | None:
    return parse_experience((getattr(role, "details", None) or {}).get("EXPERIENCE"))


def format_experience(low: Decimal | None, high: Decimal | None) -> str | None:
    if low is None:
        return None
    lo = f"{low:g}"
    if high is None:
        return f"{lo}+ years"
    return f"{lo} years" if high == low else f"{lo}-{high:g} years"


def set_role_experience(role, low: Decimal | None, high: Decimal | None) -> None:
    details = dict(role.details or {})
    text = format_experience(low, high)
    if text is None:
        details.pop("EXPERIENCE", None)
    else:
        details["EXPERIENCE"] = text
    role.details = details  # a new dict, so the JSONB column sees the change


def levels_for_experience(low: Decimal | float | int, high: Decimal | float | int | None) -> list[int]:
    """Levels whose experience band overlaps the years range, lowest first."""
    lo = Decimal(str(low))
    hi = lo + OPEN_ENDED_SPAN_YEARS if high is None else Decimal(str(high))
    if hi < lo:
        lo, hi = hi, lo
    out = []
    for level, b_lo, b_hi in EXPERIENCE_BANDS:
        below_top = b_hi is None or lo < b_hi
        if lo == hi:
            hit = b_lo <= lo and (b_hi is None or lo <= b_hi)  # an edge value belongs to both neighbour bands
        else:
            hit = b_lo < hi and below_top
        if hit:
            out.append(level)
    return out or [MIN_LEVEL]


def _band_midpoint(levels: list[int]) -> Decimal:
    bands = {lv: (lo, hi) for lv, lo, hi in LEVEL_BANDS}
    return (bands[min(levels)][0] + bands[max(levels)][1]) / 2


def _midpoint(low: Decimal, high: Decimal) -> Decimal:
    return (Decimal(str(low)) + Decimal(str(high))) / 2


def _fmt(levels: list[int]) -> str:
    return ", ".join(f"L{n}" for n in levels)


def resolve_levels(role, candidate_range: tuple[Decimal, Decimal] | None, candidate_years: Decimal | None) -> Resolution:
    """Candidate entries win. When he entered nothing, the company package, then the company experience, decide.

    Raises LookupError when no source can decide the levels.
    """
    role_exp = role_experience_years(role)
    by_package = levels_for_range(*candidate_range) if candidate_range else None
    by_experience = levels_for_experience(candidate_years, candidate_years) if candidate_years is not None else None
    years = candidate_years if candidate_years is not None else (role_exp[0] if role_exp else Decimal("0"))

    if by_package and by_experience:
        common = sorted(set(by_package) & set(by_experience))
        if common:
            levels, how = common, "where your package and experience agree"
        else:
            levels, how = sorted(set(by_package) | set(by_experience)), "covering both your package and your experience"
        target = _band_midpoint(levels)
        return Resolution(
            levels, "candidate_both",
            f"Levels from your package ({_fmt(by_package)}) and experience ({_fmt(by_experience)}), {how}: {_fmt(levels)}.",
            target, _midpoint(*candidate_range), years,
        )
    if by_package:
        mid = _midpoint(*candidate_range)
        return Resolution(by_package, "candidate_package", f"Levels decided by your expected package: {_fmt(by_package)}.", mid, mid, years)
    if by_experience:
        target = _band_midpoint(by_experience)
        return Resolution(by_experience, "candidate_experience", f"Levels decided by your experience: {_fmt(by_experience)}.", target, target, years)

    if role.ctc_min_lpa is not None and role.ctc_max_lpa is not None:
        lo, hi = Decimal(str(role.ctc_min_lpa)), Decimal(str(role.ctc_max_lpa))
        levels = levels_for_range(lo, hi)
        mid = _midpoint(lo, hi)
        return Resolution(
            levels, "company_package",
            f"Levels decided by the company package for this role ({lo:g}-{hi:g} LPA): {_fmt(levels)}.",
            mid, mid, years,
        )
    if role_exp is not None:
        levels = levels_for_experience(role_exp[0], role_exp[1])
        text = format_experience(role_exp[0], role_exp[1])
        target = _band_midpoint(levels)
        return Resolution(
            levels, "company_experience",
            f"Levels decided by the experience the company set for this role ({text}): {_fmt(levels)}.",
            target, target, role_exp[0],
        )
    raise LookupError("Enter your expected package, your experience, or both.")

"""Finds the package (CTC) and the experience of each role in any PDF layout.

Runs after the PDF parser. It only fills what the parser could not find, never overwrites a value:
1. Patterns in the text that follows each role name (many ways of writing a package and an experience).
2. One package or experience stated once for the whole document.
3. The LLM, for roles still missing something. Every number it returns must appear in the PDF text.
A failure here never stops an import.
"""
import json
import logging
import re
from decimal import Decimal

from backend.services.level_resolver import format_experience, parse_experience
from backend.services.pdf_service import PageText

log = logging.getLogger(__name__)

WINDOW_CHARS = 1500
MAX_WINDOWS = 3
LLM_BATCH = 10
LLM_TEXT_CHARS = 1500
DOC_HEAD_CHARS = 2500
MAX_LPA = Decimal("1000")

_NUM = r"\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?"
_DASH = r"(?:-|–|—|\bto\b)"
_CUR = r"(?:₹|Rs\.?|INR)"
_LPA = r"(?:L\.?P\.?A\.?|lacs?|lakhs?|lakh)(?:\s*(?:per\s+annum|p\.?a\.?|/\s*(?:annum|year|yr)|per\s+year))?"
_UNIT = rf"(?:{_LPA}|L\b)"

CTC_RANGE_RE = re.compile(
    rf"(?<![\w.])(?:{_CUR}\s*)?(?P<lo>{_NUM})\s*(?P<ulo>{_UNIT})?\s*{_DASH}\s*(?:{_CUR}\s*)?(?P<hi>{_NUM})\s*(?P<uhi>{_UNIT})?",
    re.IGNORECASE,
)
CTC_SINGLE_RE = re.compile(rf"(?:{_CUR}\s*)?(?P<v>{_NUM})\s*(?P<u>{_LPA})", re.IGNORECASE)
CTC_WORDS = ("ctc", "package", "salary", "compensation", "remuneration")
NOT_YEARLY = ("stipend", "per month", "/month", "a month", "monthly", "per hour", "/hour", "per day")
AFTER_NOT_CTC = re.compile(r"^\s*(?:years?|yrs?|months?|%|percent|k\b|x\b|\+?\s*years)", re.IGNORECASE)

_EXP_CONTEXT = re.compile(r"experience|\bexp\b|work(?:ing)?\s+exp|requir|minimum|at least|relevant|expected", re.IGNORECASE)
EXP_RANGE_RE = re.compile(
    rf"(?P<lo>\d+(?:\.\d+)?)\s*(?:-|–|—|\bto\b)\s*(?P<hi>\d+(?:\.\d+)?)\s*\+?\s*(?P<u>years?|yrs?|months?)",
    re.IGNORECASE,
)
EXP_PLUS_RE = re.compile(r"(?P<lo>\d+(?:\.\d+)?)\s*\+\s*(?P<u>years?|yrs?|months?)", re.IGNORECASE)
EXP_MIN_RE = re.compile(
    r"(?:minimum|min\.?|at\s+least|atleast|over|more\s+than)\s*(?:of\s*)?(?P<lo>\d+(?:\.\d+)?)\s*(?P<u>years?|yrs?|months?)",
    re.IGNORECASE,
)
EXP_ONE_RE = re.compile(r"(?P<lo>\d+(?:\.\d+)?)\s*(?P<u>years?|yrs?|months?)", re.IGNORECASE)
FRESHER_RE = re.compile(r"\b(?:freshers?|fresh\s+graduates?|entry[- ]level|new\s+grads?|campus\s+hires?|interns?|internship|trainees?)\b", re.IGNORECASE)


def _num(text: str) -> Decimal:
    return Decimal(text.replace(",", ""))


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def extract_ctc(text: str) -> tuple[Decimal, Decimal, str] | None:
    """First yearly package in the text as (min LPA, max LPA, matched text), or None."""
    flat = _flat(text)
    found: list[tuple[int, Decimal, Decimal, str]] = []

    def context(m: re.Match) -> str:
        return flat[max(0, m.start() - 45): m.end() + 25].lower()

    def monthly_or_stipend(m: re.Match) -> bool:
        before = flat[max(0, m.start() - 60): m.start()].lower()
        after = flat[m.end(): m.end() + 20].lower()
        return any(w in before or w in after for w in NOT_YEARLY)

    for m in CTC_RANGE_RE.finditer(flat):
        if monthly_or_stipend(m):
            continue
        lo, hi = _num(m.group("lo")), _num(m.group("hi"))
        has_unit = bool(m.group("ulo") or m.group("uhi"))
        if has_unit:
            pass
        elif lo >= 100000 and hi >= 100000:
            lo, hi = lo / 100000, hi / 100000
        elif any(w in flat[max(0, m.start() - 25): m.start()].lower() for w in CTC_WORDS) and not AFTER_NOT_CTC.match(flat[m.end():m.end() + 12]):
            pass
        else:
            continue
        if lo > hi:
            lo, hi = hi, lo
        if 0 < lo <= MAX_LPA and 0 < hi <= MAX_LPA:
            found.append((m.start(), lo, hi, m.group(0).strip()))
    for m in CTC_SINGLE_RE.finditer(flat):
        if monthly_or_stipend(m) or any(start <= m.start() < start + 40 for start, *_ in found):
            continue
        v = _num(m.group("v"))
        if 0 < v <= MAX_LPA:
            found.append((m.start(), v, v, m.group(0).strip()))
    if not found:
        return None
    found.sort(key=lambda x: x[0])
    _, lo, hi, raw = found[0]
    return lo, hi, raw


def _years(value: str, unit: str) -> Decimal:
    n = _num(value)
    if not unit.lower().startswith("month"):
        return n
    n = (n / 12).quantize(Decimal("0.1"))
    return Decimal(int(n)) if n == n.to_integral() else n


def extract_experience(text: str) -> str | None:
    """Experience as text such as '2-4 years', '3+ years' or 'fresher', or None."""
    flat = _flat(text)

    def near(m: re.Match) -> bool:
        return bool(_EXP_CONTEXT.search(flat[max(0, m.start() - 50): m.end() + 40]))

    for m in EXP_RANGE_RE.finditer(flat):
        if near(m):
            lo, hi = _years(m.group("lo"), m.group("u")), _years(m.group("hi"), m.group("u"))
            return format_experience(min(lo, hi), max(lo, hi))
    for m in EXP_PLUS_RE.finditer(flat):
        if near(m):
            return format_experience(_years(m.group("lo"), m.group("u")), None)
    for m in EXP_MIN_RE.finditer(flat):
        return format_experience(_years(m.group("lo"), m.group("u")), None)
    for m in EXP_ONE_RE.finditer(flat):
        if re.search(r"experience|\bexp\b", flat[m.end(): m.end() + 30], re.IGNORECASE) or near(m):
            n = _years(m.group("lo"), m.group("u"))
            return format_experience(n, n)
    if FRESHER_RE.search(flat):
        return "fresher"
    return None


def _aliases(role) -> list[str]:
    names = {role.name.strip(), (role.code or "").strip(), (role.code or "").replace("_", " ").strip()}
    return [n for n in names if len(n) >= 3]


def role_windows(roles, full_text: str) -> dict[int, list[str]]:
    """Text that follows each mention of a role (its name or code), up to the next different role."""
    hits: list[tuple[int, int, int]] = []
    for idx, role in enumerate(roles):
        for alias in _aliases(role):
            for m in re.finditer(re.escape(alias), full_text, re.IGNORECASE):
                hits.append((m.start(), m.end(), idx))
    hits.sort(key=lambda h: (h[0], -(h[1] - h[0])))
    kept: list[tuple[int, int, int]] = []
    for h in hits:
        if kept and h[0] < kept[-1][1]:
            continue
        kept.append(h)
    out: dict[int, list[str]] = {i: [] for i in range(len(roles))}
    for pos, (start, end, idx) in enumerate(kept):
        stop = min(start + WINDOW_CHARS, len(full_text))
        for nxt in kept[pos + 1:]:
            if nxt[2] != idx:
                stop = min(stop, nxt[0])
                break
        if len(out[idx]) < MAX_WINDOWS:
            out[idx].append(full_text[start:stop])
    return out


def _has_ctc(role) -> bool:
    return role.ctc_min_lpa is not None and role.ctc_max_lpa is not None


def _has_exp(role) -> bool:
    return parse_experience((role.details or {}).get("EXPERIENCE")) is not None


def _set_ctc(role, lo, hi, raw: str) -> None:
    role.ctc_min_lpa, role.ctc_max_lpa = float(lo), float(hi)
    if not role.ctc_text:
        role.ctc_text = raw


def _set_exp(role, text: str) -> None:
    role.details = {**(role.details or {}), "EXPERIENCE": text}


def _numbers_in(text: str) -> set[str]:
    return {n.lstrip("0") or "0" for n in re.findall(r"\d+(?:\.\d+)?", text.replace(",", ""))}


def _llm_fill(missing, windows, doc_head: str, call) -> int:
    filled = 0
    for i in range(0, len(missing), LLM_BATCH):
        batch = missing[i:i + LLM_BATCH]
        payload = [
            {"code": r.code, "name": r.name, "text": "\n---\n".join(windows[idx])[:LLM_TEXT_CHARS]}
            for idx, r in batch
        ]
        system = (
            "You read job-role text from a company hiring PDF. For each role find the yearly package in LPA "
            "(lakhs per annum; convert full rupee amounts) and the required experience. Use only what the text states "
            "for that role (or the company text when it clearly applies to every role). Ignore stipends and monthly pay. "
            'Answer JSON: {"roles":[{"code":"...","ctc_min_lpa":number|null,"ctc_max_lpa":number|null,'
            '"experience":"2-4 years"|"3+ years"|"fresher"|null}]}. Use null when the text does not say it. Never guess.'
        )
        user = json.dumps({"company_text": doc_head, "roles": payload}, ensure_ascii=False)
        try:
            data = json.loads(call(system, user, provider="openai", temperature=0.0))
        except Exception:
            log.exception("Reading package and experience with the LLM failed")
            continue
        by_code = {str(x.get("code")): x for x in (data.get("roles") or []) if isinstance(x, dict)}
        for idx, role in batch:
            item = by_code.get(role.code) or {}
            source_numbers = _numbers_in("\n".join(windows[idx]) + "\n" + doc_head)
            lo, hi, exp = item.get("ctc_min_lpa"), item.get("ctc_max_lpa"), item.get("experience")
            if not _has_ctc(role) and isinstance(lo, (int, float)) and isinstance(hi, (int, float)) and 0 < lo <= hi <= 1000:
                if all(_numbers_in(str(v)) <= source_numbers for v in (lo, hi)):
                    _set_ctc(role, Decimal(str(lo)), Decimal(str(hi)), f"{lo:g}-{hi:g} LPA")
                    filled += 1
            if not _has_exp(role) and isinstance(exp, str) and parse_experience(exp) is not None:
                if _numbers_in(exp) <= source_numbers | {"0"}:
                    _set_exp(role, exp.strip())
                    filled += 1
    return filled


def fill_missing_compensation(result, pages: list[PageText], use_llm: bool = False, call=None) -> None:
    """Fills ctc_min/ctc_max and the EXPERIENCE detail of roles in `result` that lack them."""
    try:
        roles = result.roles
        if not roles or all(_has_ctc(r) and _has_exp(r) for r in roles):
            return
        full_text = "\n".join(p.text for p in pages)
        windows = role_windows(roles, full_text)

        for idx, role in enumerate(roles):
            text = "\n".join(windows[idx])
            if not text:
                continue
            is_intern = re.search(r"intern|trainee", f"{role.name} {role.code}", re.IGNORECASE)
            if not _has_ctc(role) and not (is_intern and "stipend" in text.lower()):
                hit = extract_ctc(text)
                if hit:
                    _set_ctc(role, *hit)
            if not _has_exp(role):
                exp = extract_experience(text)
                if exp:
                    _set_exp(role, exp)

        # One package / experience stated once for the whole PDF applies to every role that has none.
        if any(not _has_ctc(r) for r in roles):
            hit = extract_ctc(full_text)
            if hit and len(roles) > 1 and len({m.group(0) for m in CTC_RANGE_RE.finditer(_flat(full_text))}) <= 1:
                for r in roles:
                    if not _has_ctc(r):
                        _set_ctc(r, *hit)

        still = [(i, r) for i, r in enumerate(roles) if (not _has_ctc(r) or not _has_exp(r)) and windows[i]]
        if use_llm and still:
            if call is None:
                from backend.services.llm_service import chat_json as call
            filled = _llm_fill(still, windows, full_text[:DOC_HEAD_CHARS], call)
            log.info("The LLM found %d package/experience values for %d roles", filled, len(still))
        left = [r.name for r in roles if not _has_ctc(r) and not _has_exp(r)]
        if left:
            log.warning("No package or experience found in the PDF for: %s. Set them in Admin > Roles.", ", ".join(left[:10]))
    except Exception:
        log.exception("Finding package and experience failed; the import goes on without it")

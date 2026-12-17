"""Levels written in the PDF as a heading, for example "L6 Questions" or "Level 6", before a block of questions.

Every question below such a heading, up to the next level heading or the next role, gets that level. Questions that
already carry a level (a [LEVEL: Ln] tag) are not changed, and the LLM only decides the levels the PDF does not state.
A bare "L4" line is not a heading (tables contain such cells); the line must say "level" or "questions".
"""
import logging
import re

from backend.services.pdf_service import PageText

log = logging.getLogger(__name__)

_HEADING_RE = re.compile(
    r"^(?:(?:additional|extra|advanced|more|expert|bonus)\s+)?"
    r"(?:\[\s*)?"
    r"(?:"
    r"level\s*[:\-]?\s*L?(?P<a>[1-6])"                                      # Level 6, LEVEL: L6, Level-6
    r"|L(?P<b>[1-6])\s*(?:level\b|[-:–]?\s*questions?\b|[-:–]?\s*section\b|[-:–]?\s*set\b)"  # L6 Questions
    r")"
    r"(?:\s*\])?(?:\s*\([^)]{0,40}\))?"
    r"(?:\s*[-:–]?\s*(?:level\s+)?(?:questions?|section|set|round))?\s*:?$",
    re.IGNORECASE,
)
_TYPO = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-"})
MAX_HEADING_CHARS = 60
MAX_ROLE_LINE_CHARS = 100


def heading_level(line: str) -> int | None:
    s = line.strip()
    if not s or len(s) > MAX_HEADING_CHARS:
        return None
    m = _HEADING_RE.match(s)
    return int(m.group("a") or m.group("b")) if m else None


def _compact(text: str) -> tuple[str, list[int]]:
    chars, where = [], []
    for i, ch in enumerate(text.translate(_TYPO)):
        if not ch.isspace():
            chars.append(ch)
            where.append(i)
    return "".join(chars), where


def apply_level_headings(result, pages: list[PageText]) -> int:
    """Sets `level` on questions below a level heading. Returns how many questions it set."""
    try:
        text = "\n".join(p.text for p in pages)
        events: list[tuple[int, str, int]] = []  # (position, "level"|"role", level)
        aliases = [a.lower() for r in result.roles for a in (r.name, r.code, (r.code or "").replace("_", " ")) if a and len(a) >= 3]
        pos = 0
        for line in text.split("\n"):
            lv = heading_level(line)
            if lv is not None:
                events.append((pos, "level", lv))
            elif aliases and len(line.strip()) <= MAX_ROLE_LINE_CHARS and "?" not in line:
                low = line.lower()
                if any(a in low for a in aliases):
                    events.append((pos, "role", 0))
            pos += len(line) + 1
        if not any(kind == "level" for _, kind, _ in events):
            return 0

        compact, where = _compact(text)
        starts = [w for w in where]  # compact index -> text position
        changed = 0
        for q in result.questions:
            if getattr(q, "level", None) is not None:
                continue
            key = _compact(q.question_text)[0]
            at = compact.find(key) if key else -1
            if at < 0:
                continue
            qpos = starts[at]
            current = None
            for epos, kind, lv in events:
                if epos >= qpos:
                    break
                current = lv if kind == "level" else None
            if current is not None:
                q.level = current
                changed += 1
        if changed:
            log.info("%d questions got their level from a level heading in the PDF", changed)
        return changed
    except Exception:
        log.exception("Reading level headings failed; the levels are detected as before")
        return 0

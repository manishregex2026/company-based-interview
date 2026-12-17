"""Exact parser for the "leveled question bank" layout (one block per role, question cards grouped under level headings).

Layout (text as PyMuPDF reads it):
    ROLE_ID: X | ROLE_ID_SHORT: ASE | BAND: ... | LEVEL: ... | CTC: ...      <- starts a role, followed by KEY / value lines
    QUESTIONS - X (55 technical + 1 behavioural ref) | by level L1..L6: 28 / 3 / 6 / 6 / 6 / 6
    L1 · 0-2 yrs · 3-5 LPA · 28 questions                                        <- level heading: every card below gets L1
    ASE-T01                                                                      <- card id (T, Q, R or Ln-nn)
    OOP Easy · Round1 · style:definition                                         <- topic, difficulty, round, style
    What are the four pillars of Object-Oriented Programming                     <- the question, exactly as written (may wrap)
    skill_tag: ... / source_type: ...  /  expected_answer_pointer→ ...  /  evaluation_rubric→ ...
    ASE-B01 → BEH-06                                                             <- reference to the behavioural bank (Section 3)
Question texts are copied from the PDF unchanged. Levels come from the headings when the PDF has them; when it has none
(Adani layout) the level stays empty and is decided by the normal level detection after import.
"""
import re

from backend.services.pdf_service import PageText
from backend.services.table_parser import (
    DIFFICULTIES, ParsedQuestion, ParseResult, ParsedRole, _join_wrapped, _parse_role, dedupe_questions,
)

ROLE_LINE_RE = re.compile(r"^ROLE_ID:\s*(?P<code>[A-Z][A-Z0-9_]+)\s*\|\s*ROLE_ID_SHORT:\s*(?P<short>[A-Z][A-Z0-9]*)")
LEVEL_HEAD_RE = re.compile(r"^L(?P<lv>[1-6])\s*[·•]\s*[^·•]*yrs?[^·•]*[·•][^·•]*LPA\s*[·•]\s*(?P<n>\d+)\s*questions?\s*$", re.IGNORECASE)
WEIGHT_RE = re.compile(r"^L[1-6]\s*[·•]\s*W\d+$")
FOOTER_RE = re.compile(r"\|\s*page\s+\d+\s*$", re.IGNORECASE)
QUESTIONS_LINE_RE = re.compile(r"^QUESTIONS\s*[^\w\s]*\s*(?P<code>[A-Z][A-Z0-9_]+)\s*\((?P<tech>\d+)\s*technical", re.IGNORECASE)
CARD_ID_RE = re.compile(r"^(?P<short>[A-Z][A-Z0-9]*)-(?:[TQR]\d+|L[1-6]-\d+)$")
CARD_HEAD_RE = re.compile(r"^(?P<id>[A-Z][A-Z0-9]*-(?:[TQR]\d+|L[1-6]-\d+))(?:\s+(?P<rest>\S.*))?$")
CARD_DETAIL_RE = re.compile(
    r"^(?P<topic>.+?)\s+(?P<diff>Easy|Medium|Hard)\s*[·•]\s*(?P<round>[^\s·•]+)\s*[·•]\s*style:\S+\s*$"
)
REF_RE = re.compile(r"^(?P<short>[A-Z][A-Z0-9]*)-B\d+\s*(?:→|->)\s*(?P<beh>BEH-\d+)\b")
BEH_ID_RE = re.compile(r"^BEH-\d+$")
CARD_LEVEL_RE = re.compile(r"^level:\s*L(?P<lv>[1-6])\b[^\n]*$", re.IGNORECASE)
INLINE_LEVEL_RE = re.compile(r"\s*\blevel:\s*L(?P<lv>[1-6])\s*[\u00b7\u2022]\s*weight:\s*[\d.]+\s*[\u00b7\u2022]\s*scope:\s*[\d.]+\s*$", re.IGNORECASE)
META_PREFIXES = ("level:", "skill_tag:", "source_type:", "source:", "expected_answer_pointer", "evaluation_rubric", "canonical_ref:")
SECTION3_RE = re.compile(r"^SECTION\s*3\s*[\u2014\u2013:-]", re.IGNORECASE)
SECTION4_RE = re.compile(r"^SECTION\s*4\s*[\u2014\u2013:-]", re.IGNORECASE)
SINGLE_CTC_RE = re.compile(r"(\d+(?:\.\d+)?)(?:\s*[-–]\s*(\d+(?:\.\d+)?))?\s*LPA", re.IGNORECASE)
ACRONYMS = {"ASE", "QE", "BPO", "QA", "BA", "IT", "HR", "AI", "ML", "IOT", "SCADA", "GET", "ADL", "CV", "DB", "UI", "UX"}


def _stream(pages: list[PageText]) -> list[tuple[int, str]]:
    out = []
    for page in pages:
        for raw in page.text.splitlines():
            line = raw.strip()
            if line and not WEIGHT_RE.match(line) and not FOOTER_RE.search(line):
                out.append((page.page, line))
    return out


def _card_start(stream: list[tuple[int, str]], i: int):
    """If a question card starts at stream[i], returns (question id, detail match, lines used); else None.
    The id and the 'TOPIC Easy · Round1 · style:x' detail are either on one line or on two consecutive lines."""
    head = CARD_HEAD_RE.match(stream[i][1])
    if not head:
        return None
    rest = head.group("rest")
    if rest:
        detail = CARD_DETAIL_RE.match(rest.strip())
        return (head.group("id"), detail, 1) if detail else None
    if i + 1 < len(stream):
        detail = CARD_DETAIL_RE.match(stream[i + 1][1])
        if detail:
            return head.group("id"), detail, 2
    return None


def _layout_counts(pages: list[PageText]) -> tuple[int, int, int]:
    stream = _stream(pages)
    heads = sum(1 for _, ln in stream if LEVEL_HEAD_RE.match(ln))
    cards = sum(1 for i in range(len(stream)) if _card_start(stream, i))
    roles = sum(1 for _, ln in stream if ROLE_LINE_RE.match(ln))
    return heads, cards, roles


def is_leveled_layout(pages: list[PageText]) -> bool:
    """Cards under level headings (the Accenture layout)."""
    heads, cards, roles = _layout_counts(pages)
    return heads >= 3 and cards >= 5 and roles >= 1


def _unused_should_use_leveled(pages: list[PageText]) -> bool:
    """True for the card layout with level headings, and also for the same cards without any level heading
    (the Adani layout), but only when none of the older table / key-value / card parsers recognises the PDF."""
    heads, cards, roles = _layout_counts(pages)
    if cards < 5 or roles < 1:
        return False
    if heads >= 3:
        return True
    from backend.services import table_parser

    for name in ("_is_kv_layout", "_is_card_layout"):
        check = getattr(table_parser, name, None)
        if check is not None and check(pages):
            return False
    return True


def _role_name(code: str) -> str:
    return " ".join(w if w in ACRONYMS else w.capitalize() for w in code.split("_"))


NOT_A_TITLE = ("SECTION", "→", "skill_tag", "evaluation_rubric", "expected_answer", "canonical_ref", "Text not", "source_type")


def _title_before(stream: list[tuple[int, str]], i: int, code: str) -> str:
    """The role's title is the line right above its ROLE_ID line (it can wrap onto two lines);
    falls back to a name made from the code."""
    def ok(text: str, k: int) -> bool:
        return bool(text) and len(text) <= 120 and "|" not in text and not text.endswith((".", "?", ":")) \
            and not text.startswith(NOT_A_TITLE) and not _card_start(stream, k) and not LEVEL_HEAD_RE.match(text)

    if i > 0:
        text = stream[i - 1][1].strip()
        if ok(text, i - 1):
            # a wrapped title leaves a stray ")" on the last line: join the line above it
            if text.count(")") > text.count("(") and i > 1:
                above = stream[i - 2][1].strip()
                if ok(above, i - 2) and above.count("(") > above.count(")"):
                    text = f"{above} {text}"
            return text
    return _role_name(code)


def _short_ctc(text: str, limit: int = 120) -> str:
    """The CTC text column is short: long notes are cut at the first ';' and the bracket is closed."""
    text = re.sub(r"\s+", " ", text or "").strip()
    if len(text) <= limit:
        return text
    cut = text.split(";")[0].strip()
    if cut.count("(") > cut.count(")"):
        cut += ")"
    return cut[:limit].rstrip()


def _fix_ctc(role: ParsedRole) -> None:
    """The role header line wraps, so level, band and CTC are read from the KEY/value fields (which do not wrap
    mid-value); a single CTC figure means min = max. Values are shortened to fit the database columns."""
    d = role.details
    if d.get("INTERNAL_LEVEL"):
        role.level = d["INTERNAL_LEVEL"]
    if d.get("BAND") and not role.band:
        role.band = d["BAND"]
    if role.ctc_min_lpa is None:
        text = d.get("CTC_TOTAL", "") or role.ctc_text
        m = SINGLE_CTC_RE.search(text)
        if m:
            role.ctc_text = text
            role.ctc_min_lpa = float(m.group(1))
            role.ctc_max_lpa = float(m.group(2) or m.group(1))
    elif d.get("CTC_TOTAL") and len(role.ctc_text or "") < 8:
        role.ctc_text = d["CTC_TOTAL"]
    role.ctc_text = _short_ctc(role.ctc_text)
    role.level = (role.level or "")[:120]
    role.band = (role.band or "")[:120]
    role.name = re.sub(r"\s+", " ", role.name or "").strip()[:120]


def parse_leveled_cards(pages: list[PageText]) -> ParseResult:
    result = ParseResult()
    stream = _stream(pages)
    role_lines: dict[str, list[str]] = {}
    role_page: dict[str, int] = {}
    short_to_code: dict[str, str] = {}
    declared_tech: dict[str, int] = {}
    cards: list[dict] = []
    refs: dict[str, list[str]] = {}
    behavioural: dict[str, dict] = {}
    heading_counts: dict[tuple[str, int], int] = {}

    code: str | None = None
    level: int | None = None
    i = 0
    while i < len(stream):
        page_no, line = stream[i]

        if SECTION3_RE.match(line):
            code, level = None, None
            i += 1
            while i < len(stream) and not SECTION4_RE.match(stream[i][1]):
                if BEH_ID_RE.match(stream[i][1]):
                    beh_id, parts, j = stream[i][1], [], i + 1
                    while j < len(stream) and stream[j][1].lower() not in DIFFICULTIES and len(parts) < 8:
                        parts.append(stream[j][1])
                        j += 1
                    if j < len(stream) and len(parts) >= 2 and beh_id not in behavioural:
                        behavioural[beh_id] = {
                            "question": _join_wrapped(parts[:-1]), "value": parts[-1].replace("_", " "),
                            "diff": stream[j][1].lower(), "round": stream[j + 1][1] if j + 1 < len(stream) else "Any",
                            "page": stream[i][0],
                        }
                        i = j + 2
                        continue
                i += 1
            break

        m = ROLE_LINE_RE.match(line)
        if m:
            code, level = m.group("code"), None
            short_to_code[m.group("short")] = code
            role_page[code] = page_no
            role_lines[code] = [_title_before(stream, i, code), line]
            i += 1
            while i < len(stream) and not QUESTIONS_LINE_RE.match(stream[i][1]) and not ROLE_LINE_RE.match(stream[i][1]):
                role_lines[code].append(stream[i][1])
                i += 1
            continue

        q = QUESTIONS_LINE_RE.match(line)
        if q:
            declared_tech[q.group("code")] = int(q.group("tech"))
            i += 1
            continue

        h = LEVEL_HEAD_RE.match(line)
        if h and code:
            level = int(h.group("lv"))
            heading_counts[(code, level)] = int(h.group("n"))
            i += 1
            continue

        ref = REF_RE.match(line)
        if ref:
            refs.setdefault(ref.group("beh"), []).append(ref.group("short"))
            i += 1
            continue

        start = _card_start(stream, i) if code else None
        if start:
            qid, detail, used = start
            body: list[str] = []
            i += used
            card_level = None
            while i < len(stream) and not stream[i][1].startswith(META_PREFIXES):
                nxt = stream[i][1]
                if _card_start(stream, i) or LEVEL_HEAD_RE.match(nxt) or ROLE_LINE_RE.match(nxt) or REF_RE.match(nxt):
                    break
                body.append(nxt)
                i += 1
            # the card's own "level: L5 · weight: 10 · scope: 4" line (after the question text) decides the level
            while i < len(stream) and not (_card_start(stream, i) or ROLE_LINE_RE.match(stream[i][1]) or LEVEL_HEAD_RE.match(stream[i][1])):
                found = CARD_LEVEL_RE.match(stream[i][1])
                if found:
                    card_level = int(found.group("lv"))
                    break
                if stream[i][1].startswith(("expected_answer_pointer", "evaluation_rubric")):
                    break
                i += 1
            joined = _join_wrapped(body)
            inline = INLINE_LEVEL_RE.search(joined)
            if inline:  # the level text was glued onto the question text
                card_level = card_level or int(inline.group("lv"))
                body = [joined[: inline.start()]]
            cards.append({"id": qid, "code": code, "level": card_level or level, "body": body, "page": page_no, **detail.groupdict()})
            continue
        i += 1

    for rcode, lines in role_lines.items():
        role = _parse_role(role_page[rcode], lines, 1, len(lines))
        _fix_ctc(role)
        result.roles.append(role)

    per_role_level: dict[tuple[str, int], int] = {}
    per_role_total: dict[str, int] = {}
    for c in cards:
        text = _join_wrapped(c["body"])
        if not text:
            result.warnings.append(f"Page {c['page']}: question {c['id']} has no text")
            continue
        per_role_total[c["code"]] = per_role_total.get(c["code"], 0) + 1
        if c["level"] is not None:
            per_role_level[(c["code"], c["level"])] = per_role_level.get((c["code"], c["level"]), 0) + 1
        result.questions.append(ParsedQuestion(
            question_text=text, domain=c["topic"].strip(), difficulty=c["diff"].lower(), roles=[c["code"]],
            round=c["round"], leadership_principle=None, page=c["page"], level=c["level"],
        ))

    for key, expected in heading_counts.items():
        got = per_role_level.get(key, 0)
        if got != expected:
            result.warnings.append(f"{key[0]} L{key[1]}: the heading says {expected} questions but {got} were read")
    for rcode, expected in declared_tech.items():
        got = per_role_total.get(rcode, 0)
        if got != expected:
            result.warnings.append(f"{rcode}: the PDF says {expected} technical questions but {got} were read")

    for beh_id, row in behavioural.items():
        codes = [short_to_code[s] for s in refs.get(beh_id, []) if s in short_to_code]
        result.questions.append(ParsedQuestion(
            question_text=row["question"], domain="BEHAVIOURAL", difficulty=row["diff"],
            roles=sorted(set(codes)) or ["ALL"], round=row["round"], leadership_principle=row["value"], page=row["page"],
        ))

    raw = result.questions
    result.raw_count = len(raw)
    result.questions = dedupe_questions(raw)
    result.duplicates_skipped = len(raw) - len(result.questions)
    for role in result.roles:
        if not any(role.code in q.roles for q in result.questions):
            result.warnings.append(f"Page {role.page}: no questions found for role {role.code!r}")
    return result


def _parse_best_inner(pages: list[PageText], builtin) -> ParseResult:
    """Entry point used by table_parser.parse_pages.
    - No card layout: the normal parsers run, nothing changes.
    - Cards under level headings (Accenture): this parser is used.
    - Cards without headings (Adani): both parsers run and the one that reads more questions wins;
      on a tie the normal parser's result is kept, so PDFs that already import correctly are not affected."""
    heads, cards, roles = _layout_counts(pages)
    if cards < 5 or roles < 1:
        return builtin(pages)
    mine = parse_leveled_cards(pages)
    if heads >= 3:
        return mine
    try:
        other = builtin(pages)
    except Exception:
        return mine
    return mine if len(mine.questions) > len(other.questions) else other


TRAILING_META_RE = re.compile(r"\s*\blevel:\s*L(?P<lv>[1-6])\b.*$", re.IGNORECASE | re.DOTALL)


def parse_best(pages: list[PageText], builtin) -> ParseResult:
    """Runs the best parser, then makes sure no question text still carries the card's
    'level: L5 · weight: 10 · scope: 4' line (whichever parser produced it): the text is cut
    there and the level goes to the level field instead."""
    result = _parse_best_inner(pages, builtin)
    for q in result.questions:
        found = TRAILING_META_RE.search(q.question_text or "")
        if found:
            q.question_text = q.question_text[: found.start()].strip()
            if not getattr(q, "level", None):
                q.level = int(found.group("lv"))
    return result

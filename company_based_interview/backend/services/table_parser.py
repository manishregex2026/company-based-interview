"""Structured PDF parser: one role per page plus its question table. Deterministic, no LLM.

Page layout (as text from PyMuPDF):
    <Role title>
    ROLE_ID: X | BAND: 7 | LEVEL: ... | CTC: Rs 35-45 LPA (est.)
    KEY / value pairs (ROLE_ID, EXPERIENCE, PRIMARY_SKILLS, ...)
    QUESTIONS - ROLE_ID
    QUESTION / TYPE / DIFF / ROLES / ROUND        <- table header
    <question lines> TYPE Difficulty <role lines> Round     <- each row
"""
import hashlib
import re
from dataclasses import dataclass, field

from backend.services.pdf_service import PageText

HEADER_WORDS = {"QUESTION", "TYPE", "DIFF", "ROLES", "ROUND"}
DIFFICULTIES = {"easy", "medium", "hard"}
KNOWN_KEYS = {
    "ROLE_ID", "INTERNAL_LEVEL", "BAND", "CTC_TOTAL", "TARGET_BATCHES", "RECURRENCE", "ELIGIBILITY",
    "EXPERIENCE", "WORK_NATURE", "TEAM_STRUCTURE", "OFFER_COMPONENTS", "PRIMARY_SKILLS",
    "SECONDARY_SKILLS", "INTERVIEW_FOCUS",
}

TYPE_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
ROUND_RE = re.compile(
    r"^(OA|HR|Any|Round\s*\d+|R\d+|Onsite\w*|Managerial|Technical|Final|Screening|Phone\s*Screen|Loop\d*)$",
    re.IGNORECASE,
)
# Only ROLE_ID is required. BAND, LEVEL and CTC are optional and may be missing.
META_RE = re.compile(r"^ROLE_ID:\s*(?P<code>[^\s|]+)\s*(?:\|.*)?$")
META_BAND_RE = re.compile(r"BAND:\s*([^|]+)", re.IGNORECASE)
META_LEVEL_RE = re.compile(r"(?:^|\|)\s*LEVEL:\s*([^|]+)", re.IGNORECASE)
META_CTC_RE = re.compile(r"CTC:\s*(.+)$", re.IGNORECASE)
# "QUESTIONS - ROLE_ID": the separator can be any symbol
QUESTIONS_RE = re.compile(r"^QUESTIONS\s*[^\w\s]*\s*(?P<code>[A-Z][A-Z0-9_]+)\s*$")
SECTION_RE = re.compile(r"^SECTION\s*\d+", re.IGNORECASE)
END_RE = re.compile(r"^END OF DOCUMENT", re.IGNORECASE)
# Plain numbered question: "12. How does ...". No type, difficulty or round columns.
NUMBERED_RE = re.compile(r"^(?:Q\s*)?(?P<n>\d{1,4})\s*[.):\-]\s+(?P<text>\S.*)$", re.IGNORECASE)
LP_RE = re.compile(r"\s*\[LP:\s*([^\]]+?)\s*\]")
LEVEL_RE = re.compile(r"\s*\[LEVEL:\s*L?([1-6])\s*\]", re.IGNORECASE)
CTC_RE = re.compile(r"(\d+(?:\.\d+)?)\s*[-\u2013]\s*(\d+(?:\.\d+)?)\s*LPA", re.IGNORECASE)


@dataclass
class ParsedRole:
    name: str
    code: str
    band: str
    level: str
    ctc_text: str
    ctc_min_lpa: float | None
    ctc_max_lpa: float | None
    details: dict[str, str] = field(default_factory=dict)
    page: int = 0


@dataclass
class ParsedQuestion:
    question_text: str
    domain: str
    difficulty: str
    roles: list[str]  # role codes, or ["ALL"]
    round: str | None
    leadership_principle: str | None
    page: int
    level: int | None = None  # 1..6 when the PDF carries a [LEVEL: Ln] tag


@dataclass
class ParseResult:
    roles: list[ParsedRole] = field(default_factory=list)
    questions: list[ParsedQuestion] = field(default_factory=list)  # unique questions only
    warnings: list[str] = field(default_factory=list)
    raw_count: int = 0            # total rows in the PDF, duplicates included
    duplicates_skipped: int = 0   # duplicate rows that were dropped


def _join_wrapped(lines: list[str]) -> str:
    """Joins wrapped lines. A line ending in '-' is joined without a space (low- + latency)."""
    out = ""
    for line in lines:
        if not out:
            out = line
        elif out.endswith("-") and len(out) > 1 and out[-2].isalnum():
            out += line
        else:
            out += " " + line
    return re.sub(r"\s+", " ", out).strip()


def _parse_role(page_no: int, lines: list[str], meta_idx: int, end_idx: int) -> ParsedRole:
    meta = META_RE.match(lines[meta_idx])
    name = lines[meta_idx - 1] if meta_idx > 0 else meta.group("code")
    meta_line = lines[meta_idx]
    band_m, level_m, ctc_m = META_BAND_RE.search(meta_line), META_LEVEL_RE.search(meta_line), META_CTC_RE.search(meta_line)
    ctc_text = ctc_m.group(1).strip() if ctc_m else ""
    ctc = CTC_RE.search(ctc_text)

    details: dict[str, str] = {}
    key: str | None = None
    buf: list[str] = []
    for line in lines[meta_idx + 1:end_idx]:
        if line in KNOWN_KEYS or re.fullmatch(r"SELECTION_STAGE_\d+", line):
            if key:
                details[key] = _join_wrapped(buf)
            key, buf = line, []
        elif key:
            buf.append(line)
    if key:
        details[key] = _join_wrapped(buf)

    return ParsedRole(
        name=name, code=meta.group("code"), band=band_m.group(1).strip() if band_m else "",
        level=level_m.group(1).strip() if level_m else "",
        ctc_text=ctc_text,
        ctc_min_lpa=float(ctc.group(1)) if ctc else None,
        ctc_max_lpa=float(ctc.group(2)) if ctc else None,
        details=details, page=page_no,
    )


def _parse_rows(lines: list[str], start: int, page_no: int, warnings: list[str]) -> list[ParsedQuestion]:
    rows: list[ParsedQuestion] = []
    qbuf: list[str] = []
    i, n = start, len(lines)

    while i < n:
        line = lines[i]
        if END_RE.match(line):
            qbuf = []
            break
        if SECTION_RE.match(line):
            qbuf = []
            i += 1
            continue
        if line == "QUESTION" and lines[i + 1:i + 5] == ["TYPE", "DIFF", "ROLES", "ROUND"]:
            qbuf = []
            i += 5
            continue
        if not qbuf and line in HEADER_WORDS:
            i += 1
            continue

        is_type = bool(qbuf) and TYPE_RE.match(line) and i + 1 < n and lines[i + 1].lower() in DIFFICULTIES
        if not is_type:
            qbuf.append(line)
            i += 1
            continue

        domain, difficulty = line, lines[i + 1].lower()
        j, frags, round_ = i + 2, [], None
        while j < n:
            if frags and ROUND_RE.match(lines[j]):
                round_ = lines[j]
                j += 1
                break
            if len(frags) >= 3:
                break
            frags.append(lines[j])
            j += 1

        question = _join_wrapped(qbuf)
        if round_ is None:
            warnings.append(f"Page {page_no}: ROUND not found, row: {question[:60]!r}")
            frags = frags[:1]
            j = i + 3

        lp = LP_RE.search(question)
        question = LP_RE.sub("", question).strip()
        level_tag = LEVEL_RE.search(question)
        question = LEVEL_RE.sub("", question).strip()
        roles_raw = "".join(frags)
        roles = [r.strip() for r in re.split(r"[,;|]", roles_raw) if r.strip()]

        rows.append(ParsedQuestion(
            question_text=question, domain=domain, difficulty=difficulty, roles=roles,
            round=round_, leadership_principle=lp.group(1) if lp else None, page=page_no,
            level=int(level_tag.group(1)) if level_tag else None,
        ))
        qbuf, i = [], j

    if qbuf:
        warnings.append(f"Page {page_no}: leftover text could not form a row: {' '.join(qbuf)[:80]!r}")
    return rows


def _find_questions_start(lines: list[str], meta_idx: int) -> int | None:
    """Index of the line just before the questions on a role page that has no "QUESTIONS - CODE" line.

    The first numbered item wins; otherwise a short heading that mentions "questions" is used."""
    for i in range(meta_idx + 1, len(lines)):
        if NUMBERED_RE.match(lines[i]):
            return i - 1
    for i in range(meta_idx + 1, len(lines) - 1):
        if "question" in lines[i].lower() and len(lines[i]) <= 60:
            return i
    return None


def _parse_numbered(lines: list[str], start: int, page_no: int, code: str, carry: list[str]) -> tuple[list[ParsedQuestion], list[str]]:
    """Reads "N. question text" items. Wrapped lines are joined; an open item carries over to the next page.

    Returns the finished questions and the still-open text buffer.
    """
    rows: list[ParsedQuestion] = []
    buf = list(carry)

    def flush() -> None:
        if buf:
            text = _join_wrapped(buf)
            if text:
                rows.append(ParsedQuestion(
                    question_text=text, domain="", difficulty="", roles=[code] if code else [],
                    round=None, leadership_principle=None, page=page_no,
                ))
            buf.clear()

    for line in lines[start:]:
        if END_RE.match(line):
            break
        m = NUMBERED_RE.match(line)
        if m:
            flush()
            buf.append(m.group("text"))
        elif buf:
            buf.append(line)
    return rows, buf


# ---------------------------------------------------------------------------
# Key/value question blocks: every field of a question sits on its own line.
#
#   SWEA-T01 - DSA_ARRAYS - Easy          <- block heading (ignored)
#   question_id / SWEA-T01 / role_id / SOFTWARE_ENGINEER_ANALYST / question / <text> / type / ...
#
# Behavioural questions are defined once in "SECTION 3" (BEH-01 ...) and each role only
# references one of them (SWEA-B01 -> BEH-05).
# ---------------------------------------------------------------------------
KNOWN_KEYS |= {"ROLE_ID_SHORT", "COMPANY_LEVEL"}

KV_FIELDS = [
    "question_id", "role_id", "question", "type", "difficulty_level", "round", "style", "skill_tag",
    "topic_key", "source_provenance", "expected_answer_pointer", "evaluation_rubric",
]
KV_REF_FIELDS = [
    "question_id", "role_id", "kind", "canonical_ref", "lp_value", "difficulty_level", "round", "style",
    "source_provenance", "note",
]
KV_ID_RE = re.compile(r"^[A-Z][A-Z0-9]*-[TB]\d+$")
KV_HEADING_RE = re.compile(r"^[A-Z][A-Z0-9]*-[TB]\d+\s*(?:—|–|-|→)")
KV_QUESTIONS_RE = re.compile(r"^QUESTIONS\s*(?:—|–|-)\s*[A-Z]")
KV_BEH_RE = re.compile(r"^BEH-\d+$")
KV_TOTAL_RE = re.compile(r"QUESTIONS_COUNT\s*:\s*(\d+)")


def _is_kv_layout(pages: list[PageText]) -> bool:
    found = 0
    for page in pages:
        lines = [ln.strip() for ln in page.text.splitlines() if ln.strip()]
        for i, ln in enumerate(lines[:-1]):
            if ln == "question_id" and KV_ID_RE.match(lines[i + 1]):
                found += 1
                if found >= 3:
                    return True
    return False


def _kv_stream(pages: list[PageText]) -> list[tuple[int, str]]:
    """All lines of the document in order, as (page, line). Stops at the JSON companion export."""
    out: list[tuple[int, str]] = []
    for page in pages:
        for ln in page.text.splitlines():
            ln = ln.strip()
            if not ln:
                continue
            if re.match(r"^SECTION\s*5\b", ln, re.IGNORECASE):
                return out
            out.append((page.page, ln))
    return out


def _read_block(stream, start: int, fields: list[str], one_line_last: bool) -> tuple[dict[str, str], int]:
    """Reads one block whose first line is 'question_id'. Returns its fields and the index after it."""
    values: dict[str, list[str]] = {}
    current = -1
    i = start
    while i < len(stream):
        _, line = stream[i]
        if i > start and (KV_HEADING_RE.match(line) or META_RE.match(line) or SECTION_RE.match(line)
                          or END_RE.match(line) or line == "question_id"):
            break
        idx = fields.index(line) if line in fields else -1
        if idx > current:  # fields come in a fixed order; a later field name starts the next field
            current = idx
            values[line] = []
        elif current >= 0:
            values[fields[current]].append(line)
            if one_line_last and fields[current] == fields[-1]:
                i += 1
                break
        i += 1
    return {k: _join_wrapped(v) for k, v in values.items()}, i


def _parse_kv(pages: list[PageText]) -> ParseResult:
    result = ParseResult()
    stream = _kv_stream(pages)
    full_text = "\n".join(p.text for p in pages)

    role_lines: dict[str, list[str]] = {}
    role_page: dict[str, int] = {}
    current_role: str | None = None
    blocks: list[dict[str, str]] = []
    block_pages: list[int] = []
    behavioural: dict[str, dict[str, str]] = {}
    refs: dict[str, list[str]] = {}

    i = 0
    while i < len(stream):
        page_no, line = stream[i]

        if META_RE.match(line):
            current_role = META_RE.match(line).group("code")
            title = stream[i - 1][1] if i > 0 else current_role
            role_lines[current_role] = [title, line]
            role_page[current_role] = page_no
            i += 1
            while i < len(stream) and not KV_QUESTIONS_RE.match(stream[i][1]) and not META_RE.match(stream[i][1]):
                role_lines[current_role].append(stream[i][1])
                i += 1
            # the next role's title line was read as a detail line: drop it
            if i < len(stream) and META_RE.match(stream[i][1]) and len(role_lines[current_role]) > 2:
                role_lines[current_role].pop()
            continue

        if line == "question_id" and i + 1 < len(stream) and KV_ID_RE.match(stream[i + 1][1]):
            is_ref = "-B" in stream[i + 1][1]
            fields, nxt = _read_block(stream, i, KV_REF_FIELDS if is_ref else KV_FIELDS, one_line_last=is_ref)
            if is_ref:
                ref = re.search(r"BEH-\d+", fields.get("canonical_ref", ""))
                if ref and fields.get("role_id"):
                    refs.setdefault(ref.group(0), []).append(fields["role_id"])
            else:
                blocks.append(fields)
                block_pages.append(page_no)
            i = nxt
            continue

        if KV_BEH_RE.match(line):
            row: list[str] = []
            j = i + 1
            while j < len(stream) and stream[j][1].lower() not in DIFFICULTIES and len(row) < 8:
                row.append(stream[j][1])
                j += 1
            if j < len(stream) and len(row) >= 2:
                behavioural[line] = {
                    "question": _join_wrapped(row[:-1]), "lp_value": row[-1],
                    "difficulty_level": stream[j][1], "round": stream[j + 1][1] if j + 1 < len(stream) else "Any",
                    "page": str(page_no),
                }
                i = j + 2
                continue
        if re.match(r"^QUESTION_ID_INDEX", line):
            break
        i += 1

    for code, lines in role_lines.items():
        role = _parse_role(role_page[code], lines, 1, len(lines))
        if role.ctc_min_lpa is None:  # the heading line wraps, so use the CTC_TOTAL detail instead
            role.ctc_text = role.details.get("CTC_TOTAL", "") or role.ctc_text
            ctc = CTC_RE.search(role.ctc_text)
            if ctc:
                role.ctc_min_lpa, role.ctc_max_lpa = float(ctc.group(1)), float(ctc.group(2))
        if not role.band:
            role.band = role.details.get("BAND", "")
        if not role.level:
            role.level = role.details.get("INTERNAL_LEVEL", "")
        result.roles.append(role)

    for fields, page_no in zip(blocks, block_pages):
        text = fields.get("question", "")
        if not text:
            result.warnings.append(f"Page {page_no}: question {fields.get('question_id', '?')} has no text")
            continue
        result.questions.append(ParsedQuestion(
            question_text=text, domain=fields.get("type", ""), difficulty=fields.get("difficulty_level", "").lower(),
            roles=[fields.get("role_id", "")] if fields.get("role_id") else [], round=fields.get("round") or None,
            leadership_principle=None, page=page_no,
        ))

    for beh_id, row in behavioural.items():
        result.questions.append(ParsedQuestion(
            question_text=row["question"], domain="BEHAVIOURAL", difficulty=row["difficulty_level"].lower(),
            roles=refs.get(beh_id) or ["ALL"], round=row["round"],
            leadership_principle=row["lp_value"].replace("_", " "), page=int(row["page"]),
        ))

    raw = result.questions
    result.raw_count = len(raw)
    result.questions = dedupe_questions(raw)
    result.duplicates_skipped = len(raw) - len(result.questions)

    for role in result.roles:
        if not any(role.code in q.roles for q in result.questions):
            result.warnings.append(f"Page {role.page}: no questions found for role {role.code!r}")
    known = {r.code for r in result.roles} | {"ALL"}
    for q in result.questions:
        for code in q.roles:
            if code not in known:
                result.warnings.append(f"Page {q.page}: unknown role code {code!r} in {q.question_text[:40]!r}")
    declared = KV_TOTAL_RE.search(full_text)
    if declared and int(declared.group(1)) != len(raw):
        result.warnings.append(f"The PDF says it has {declared.group(1)} questions but {len(raw)} were read")
    return result


# ---- question-card layout: "SWE-Q01 DSA_ARRAYS · Easy · OA · style:applied", then the question, then "skill_tag: ..."
CARD_DETAIL = (
    r"(?P<topic>[A-Z0-9_]+)\s*[·•]\s*(?P<diff>Easy|Medium|Hard)\s*[·•]\s*(?P<round>\w+)\s*[·•]\s*style:\S+\s*$"
)
CARD_HEAD_RE = re.compile(r"^(?P<short>[A-Z][A-Z0-9]*)-Q(?P<num>\d+)\s*(?:" + CARD_DETAIL + r")?$")
CARD_DETAIL_RE = re.compile("^" + CARD_DETAIL)
CARD_REF_RE = re.compile(r"^(?P<short>[A-Z][A-Z0-9]*)-B\d+\s*(?:→|->)\s*(?P<beh>BEH-\d+)\b")
CARD_SHORT_RE = re.compile(r"ROLE_ID_SHORT\s*[:\s]\s*([A-Z][A-Z0-9]*)")


def _card_header(stream, i):
    """(match data, lines used) when stream[i] starts a question card: the QID, then topic, difficulty, round, style."""
    head = CARD_HEAD_RE.match(stream[i][1])
    if not head:
        return None
    data = head.groupdict()
    if data.get("topic"):
        return data, 1
    if i + 1 < len(stream):
        detail = CARD_DETAIL_RE.match(stream[i + 1][1])
        if detail:
            return {**data, **detail.groupdict()}, 2
    return None


def _is_card_layout(pages: list[PageText]) -> bool:
    stream = _kv_stream(pages)
    return sum(1 for i in range(len(stream)) if _card_header(stream, i)) >= 3


def _parse_cards(pages: list[PageText]) -> ParseResult:
    result = ParseResult()
    stream = _kv_stream(pages)
    full_text = "\n".join(p.text for p in pages)

    role_lines: dict[str, list[str]] = {}
    role_page: dict[str, int] = {}
    short_to_code: dict[str, str] = {}
    cards: list[tuple[str, dict, list[str], int]] = []
    refs: dict[str, list[str]] = {}
    behavioural: dict[str, dict] = {}

    i = 0
    while i < len(stream):
        page_no, line = stream[i]

        if META_RE.match(line):
            code = META_RE.match(line).group("code")
            title = stream[i - 1][1] if i > 0 else code
            role_lines[code] = [title, line]
            role_page[code] = page_no
            short = CARD_SHORT_RE.search(line)
            if short:
                short_to_code[short.group(1)] = code
            i += 1
            while i < len(stream) and not KV_QUESTIONS_RE.match(stream[i][1]) and not META_RE.match(stream[i][1]):
                role_lines[code].append(stream[i][1])
                i += 1
            if i < len(stream) and META_RE.match(stream[i][1]) and len(role_lines[code]) > 2:
                role_lines[code].pop()
            continue

        header = _card_header(stream, i)
        if header:
            head, used = header
            body: list[str] = []
            i += used
            while i < len(stream) and not stream[i][1].startswith("skill_tag:"):
                if _card_header(stream, i) or META_RE.match(stream[i][1]):
                    break
                body.append(stream[i][1])
                i += 1
            cards.append((head["short"], head, body, page_no))
            continue

        ref = CARD_REF_RE.match(line)
        if ref:
            refs.setdefault(ref.group("beh"), []).append(ref.group("short"))
            i += 1
            continue

        if KV_BEH_RE.match(line) and line not in behavioural:
            parts: list[str] = []
            j = i + 1
            while j < len(stream) and stream[j][1].lower() not in DIFFICULTIES and len(parts) < 8:
                parts.append(stream[j][1])
                j += 1
            if j < len(stream) and len(parts) >= 2:
                behavioural[line] = {
                    "question": _join_wrapped(parts[:-1]), "value": parts[-1], "diff": stream[j][1],
                    "round": stream[j + 1][1] if j + 1 < len(stream) else "Any", "page": page_no,
                }
                i = j + 2
                continue
        if re.match(r"^SECTION\s*4\s*(?:\u2014|\u2013|-)\s*SOURCES", line, re.IGNORECASE):
            break
        i += 1

    for code, lines in role_lines.items():
        role = _parse_role(role_page[code], lines, 1, len(lines))
        if role.ctc_min_lpa is None:
            role.ctc_text = role.details.get("CTC_TOTAL", "") or role.ctc_text
            ctc = CTC_RE.search(role.ctc_text)
            if ctc:
                role.ctc_min_lpa, role.ctc_max_lpa = float(ctc.group(1)), float(ctc.group(2))
        if not role.band:
            role.band = role.details.get("BAND", "")
        if not role.level:
            role.level = role.details.get("INTERNAL_LEVEL", "")
        result.roles.append(role)

    for short, head, body, page_no in cards:
        text = _join_wrapped(body)
        qid = f"{short}-Q{head['num']}"
        code = short_to_code.get(short)
        if not text:
            result.warnings.append(f"Page {page_no}: question {qid} has no text")
            continue
        if not code:
            result.warnings.append(f"Page {page_no}: question {qid} has an unknown role prefix {short!r}")
            continue
        result.questions.append(ParsedQuestion(
            question_text=text, domain=head["topic"], difficulty=head["diff"].lower(), roles=[code],
            round=head["round"], leadership_principle=None, page=page_no,
        ))

    for beh_id, row in behavioural.items():
        codes = [short_to_code[s] for s in refs.get(beh_id, []) if s in short_to_code]
        result.questions.append(ParsedQuestion(
            question_text=row["question"], domain="BEHAVIOURAL", difficulty=row["diff"].lower(),
            roles=sorted(set(codes)) or ["ALL"], round=row["round"],
            leadership_principle=row["value"], page=row["page"],
        ))

    raw = result.questions
    result.raw_count = len(raw)
    result.questions = dedupe_questions(raw)
    result.duplicates_skipped = len(raw) - len(result.questions)
    for role in result.roles:
        if not any(role.code in q.roles or "ALL" in q.roles for q in result.questions):
            result.warnings.append(f"Page {role.page}: no questions found for role {role.code!r}")
    declared = KV_TOTAL_RE.search(full_text)
    if declared and int(declared.group(1)) != len(raw):
        result.warnings.append(f"The PDF says it has {declared.group(1)} questions but {len(raw)} were read")
    return result


def question_hash(text: str) -> str:
    """Hash of the normalized text: ignores case, punctuation and extra spaces."""
    normalized = re.sub(r"[^a-z0-9 ]+", " ", text.lower())
    return hashlib.sha256(re.sub(r"\s+", " ", normalized).strip().encode()).hexdigest()


def dedupe_questions(questions: list[ParsedQuestion]) -> list[ParsedQuestion]:
    """Keeps the first occurrence of a repeated question and merges the roles of the duplicates into it."""
    seen: dict[str, ParsedQuestion] = {}
    for q in questions:
        key = question_hash(q.question_text)
        if key not in seen:
            seen[key] = q
        else:
            kept = seen[key]
            kept.roles += [r for r in q.roles if r not in kept.roles]
    return list(seen.values())


def _parse_pages_builtin(pages: list[PageText]) -> ParseResult:
    if _is_kv_layout(pages):
        return _parse_kv(pages)
    if _is_card_layout(pages):
        return _parse_cards(pages)
    result = ParseResult()
    in_table = False
    current_code = ""
    open_buf: list[str] = []
    page_lines: dict[int, list[str]] = {}

    for page in pages:
        lines = [ln.strip() for ln in page.text.splitlines() if ln.strip()]
        if not lines:
            continue
        page_lines[page.page] = lines

        meta_idx = next((i for i, ln in enumerate(lines) if META_RE.match(ln)), None)
        q_idx = next((i for i, ln in enumerate(lines) if QUESTIONS_RE.match(ln)), None)

        if meta_idx is not None:
            end = q_idx if q_idx is not None else len(lines)
            result.roles.append(_parse_role(page.page, lines, meta_idx, end))

        if meta_idx is not None and q_idx is None:
            q_idx = _find_questions_start(lines, meta_idx)
        if q_idx is not None:
            start = q_idx + 1
        elif in_table:
            start = 0
        else:
            continue

        if q_idx is not None:
            if open_buf:
                result.questions.append(ParsedQuestion(
                    question_text=_join_wrapped(open_buf), domain="", difficulty="",
                    roles=[current_code] if current_code else [], round=None,
                    leadership_principle=None, page=page.page - 1,
                ))
                open_buf = []
            q_match = QUESTIONS_RE.match(lines[q_idx])
            if q_match:
                current_code = q_match.group("code")
            elif meta_idx is not None:
                current_code = META_RE.match(lines[meta_idx]).group("code")
        body = lines[start:]
        numbered = sum(1 for ln in body if NUMBERED_RE.match(ln)) >= 2 or (open_buf and bool(body))
        if numbered and not any(ln in HEADER_WORDS for ln in body[:6]):
            rows, open_buf = _parse_numbered(lines, start, page.page, current_code, open_buf)
            if open_buf and page is pages[-1]:
                rows.append(ParsedQuestion(
                    question_text=_join_wrapped(open_buf), domain="", difficulty="",
                    roles=[current_code] if current_code else [], round=None,
                    leadership_principle=None, page=page.page,
                ))
                open_buf = []
        else:
            rows = _parse_rows(lines, start, page.page, result.warnings)
        result.questions.extend(rows)
        in_table = q_idx is not None or bool(rows)

    raw = result.questions
    result.raw_count = len(raw)
    result.questions = dedupe_questions(raw)
    result.duplicates_skipped = len(raw) - len(result.questions)

    for role in result.roles:
        if not any(role.code in q.roles for q in result.questions):
            near = (page_lines.get(role.page, [])[-6:] + page_lines.get(role.page + 1, [])[:4])
            result.warnings.append(
                f"Page {role.page}: no questions found for role {role.code!r}. Text near it: {' / '.join(near)[:300]}"
            )

    known = {r.code for r in result.roles} | {"ALL"}
    for q in result.questions:
        for code in q.roles:
            if code not in known:
                result.warnings.append(f"Page {q.page}: unknown role code {code!r} in {q.question_text[:40]!r}")
    return result


def parse_pages(pages: list[PageText]) -> ParseResult:
    from backend.services.leveled_cards_parser import parse_best

    return parse_best(pages, _parse_pages_builtin)

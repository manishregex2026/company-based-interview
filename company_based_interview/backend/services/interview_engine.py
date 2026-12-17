"""Interview loop: start -> answer -> (follow-up | next question | finish). All decisions live here, not in the LLM."""
import logging
import os
import re
import uuid
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from backend.models.enums import SessionStatus
from backend.models.interview_runtime import CandidateAnswer, InterviewEvaluation, SessionQuestion
from backend.models.interview_setup import InterviewSession
from backend.schemas.flow import EvaluationOut, FlowQuestion, LogItem, StepResult
from backend.database.session import SessionLocal
from backend.services import background_eval
from backend.services.evaluator_service import Evaluation, evaluate_answer, is_echo, quick_decision
from backend.services import usage_tracker
from backend.services.package_service import Mix
from backend.services.selection_service import build_plan, next_planned

_STOPWORDS = {
    "a", "an", "the", "is", "are", "was", "were", "of", "to", "and", "or", "you", "your", "can", "could",
    "would", "what", "how", "why", "do", "does", "did", "in", "on", "it", "me", "about", "they", "them",
    "please", "tell", "explain", "describe", "between",
}
ORIGINAL_WEIGHT = 0.4   # final score of a question that had a follow-up
FOLLOWUP_WEIGHT = 0.6

NO_ANSWER_LIMIT = 3  # this many non-answers in a row end the interview
MIN_FOLLOWUP_WORDS = 4  # an answer shorter than this never gets a follow-up
NO_ANSWER_MAX_WORDS = 12  # a longer answer is always treated as a real attempt
_NON_ANSWER_PATTERNS = [
    re.compile(r"\b(do\s*n[o']?t|dont|do not|did not|didn't|cannot|can't|cant)\s+(really\s+)?(know|remember|recall)\b"),
    re.compile(r"\bno\s+(any\s+)?(idea|answer|clue)\b"),
    re.compile(r"\b(have|got)\s+nothing\s+to\s+(say|answer)\b"),
    re.compile(r"\bnot\s+sure\b"),
    re.compile(r"\bnot\s+(aware|familiar|able\s+to\s+answer)\b"),
    re.compile(r"\b(have|has)\s+no\s+(knowledge|experience|exposure)\b"),
    re.compile(r"^(sorry|i give up|no|nope)$"),
    re.compile(r"\b(pata\s+nahi|nahi\s+pata|nahi\s+aata|malum\s+nahi|maloom\s+nahi)\b"),
    re.compile(r"^(pass|skip|next|next question|no comments?|nothing)$"),
]


def is_non_answer(text: str) -> bool:
    """True for a blank answer or a short "I don't know" style answer."""
    cleaned = re.sub(r"[^a-z0-9' ]+", " ", (text or "").lower())
    cleaned = " ".join(cleaned.split())
    if not cleaned:
        return True
    if len(cleaned.split()) > NO_ANSWER_MAX_WORDS:
        return False
    return any(p.search(cleaned) for p in _NON_ANSWER_PATTERNS)


class FlowError(Exception):
    def __init__(self, message: str, status_code: int = 409):
        super().__init__(message)
        self.status_code = status_code


def _keywords(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in _STOPWORDS}


def _now() -> datetime:
    return datetime.now(timezone.utc)


RISE_WEIGHT = 0.5  # EVAL_V2: a better follow-up answer lifts the question's score by this share of the difference
DROP_WEIGHT = 0.3  # a weaker follow-up answer lowers it by this share (a follow-up probes further, it is not a second exam)
FOLLOWUP_MAX_SHARE = float(os.getenv("FOLLOWUP_MAX_SHARE", "1") or 1)  # 1 = no ceiling: every strong answer gets its one follow-up (use 0.4 to limit)
STT_MIN_WORDS_PER_SEC = float(os.getenv("STT_MIN_WORDS_PER_SEC", "1.0") or 1.0)  # fewer words per second of audio: speech was probably dropped


def combined_score(original: float, followups: float | list[float] | None) -> float:
    """The first answer is the base. Follow-up answers are extra evidence: better ones lift it by half the gap, weaker ones lower it by 30 %."""
    if followups is None:
        return round(original, 2)
    scores = [followups] if isinstance(followups, (int, float)) else list(followups)
    if not scores:
        return round(original, 2)
    if os.getenv("EVAL_V2", "on").strip().lower() == "off":
        return round(0.4 * original + 0.6 * (sum(scores) / len(scores)), 2)
    follow = sum(scores) / len(scores)
    weight = RISE_WEIGHT if follow >= original else DROP_WEIGHT
    return round(original + weight * (follow - original), 2)


def _followup_budget_ok(sqs: list[SessionQuestion]) -> bool:
    """A follow-up is asked only when need says so, and never more often than FOLLOWUP_MAX_SHARE of the main questions so far."""
    if FOLLOWUP_MAX_SHARE >= 1 or os.getenv("EVAL_V2", "on").strip().lower() == "off":
        return True
    mains = sum(1 for s in sqs if not s.is_followup)
    by_id = {s.id: s for s in sqs}
    asked = sum(1 for s in sqs if s.is_followup and not _is_retry(s, by_id))  # a hint retry is not a deeper follow-up
    return asked + 1 <= -(-FOLLOWUP_MAX_SHARE * mains // 1)


HINT_MAX_PER_INTERVIEW = 3
HINT_MAX_SCORE = 7.5  # a question that needed a hint never ends above this
ACKNOWLEDGEMENTS_WRONG = (
    "Okay, thank you. Let's move on to the next question.",
    "Alright, thanks. Let's go to the next one.",
    "Okay, noted. Let's continue with the next question.",
    "Thank you. Moving on to the next question.",
)


def _root_of(s: SessionQuestion, by_id: dict) -> SessionQuestion:
    while s.is_followup and s.parent_id in by_id:
        s = by_id[s.parent_id]
    return s


HINT_PREFIX = "Here is a hint:"  # a hint turn starts with this (the text no longer repeats the main question)


def _is_retry(s: SessionQuestion, by_id: dict) -> bool:
    """A hint turn: the follow-up text is the hint plus the main question again, so it ends with the main question's own text."""
    if not s.is_followup:
        return False
    root = _root_of(s, by_id)
    text = (root.question_text or "").strip()
    own = (s.question_text or "").strip()
    return root is not s and (own.startswith(HINT_PREFIX) or (bool(text) and own.endswith(text)))


def _hint_budget_ok(sqs: list[SessionQuestion]) -> bool:
    by_id = {s.id: s for s in sqs}
    return sum(1 for s in sqs if _is_retry(s, by_id)) < HINT_MAX_PER_INTERVIEW


def _thread(current: SessionQuestion, sqs: list[SessionQuestion]) -> list[SessionQuestion]:
    """The main question and its follow-ups up to `current`, main question first."""
    by_id = {s.id: s for s in sqs}
    chain = [current]
    while chain[-1].is_followup and chain[-1].parent_id in by_id:
        chain.append(by_id[chain[-1].parent_id])
    chain.reverse()
    return chain


def _load(db: Session, session_id: uuid.UUID) -> list[SessionQuestion]:
    return list(db.scalars(
        select(SessionQuestion)
        .options(
            selectinload(SessionQuestion.result),
            selectinload(SessionQuestion.question),
        )
        .where(SessionQuestion.session_id == session_id)
        .order_by(SessionQuestion.order_index)
    ))


def _plan(db: Session, session: InterviewSession):
    cfg = session.config
    return build_plan(
        db, cfg.job_role_id, cfg.num_questions, Mix(cfg.easy_pct, cfg.medium_pct, cfg.hard_pct), session.seed, levels=cfg.level_list
    )


def _sq_level(sq: SessionQuestion, by_id: dict | None = None) -> int | None:
    """Level of an asked question. A follow-up has no question of its own: it uses its parent's level."""
    lvl = getattr(sq, "level", None)
    if lvl is None and getattr(sq, "question", None) is not None:
        lvl = getattr(sq.question, "level", None)
    if lvl is None and sq.is_followup and by_id and sq.parent_id in by_id:
        return _sq_level(by_id[sq.parent_id], by_id)
    return lvl


def _flow_question(sq: SessionQuestion, sqs: list[SessionQuestion], total: int, prefix: str = "") -> FlowQuestion:
    # A follow-up has its own number: it counts as the next question.
    return FlowQuestion(
        session_question_id=sq.id,
        number=sum(1 for s in sqs if s.order_index < sq.order_index) + 1,
        total=total,
        text=(prefix + sq.question_text) if prefix else sq.question_text,
        is_followup=sq.is_followup,
        level=_sq_level(sq, {s.id: s for s in sqs}),
    )


def _pending(sqs: list[SessionQuestion]) -> SessionQuestion | None:
    return next((s for s in reversed(sqs) if s.evaluation is None), None)


def start_interview(db: Session, session: InterviewSession) -> StepResult:
    if session.status in (SessionStatus.COMPLETED, SessionStatus.ABANDONED):
        raise FlowError("This interview is already finished")
    if session.status == SessionStatus.IN_PROGRESS:
        return current_step(db, session)

    plan = _plan(db, session)
    if not plan.items:
        raise FlowError("This role has no approved questions")

    first = plan.items[0]
    now = _now()
    session.status = SessionStatus.IN_PROGRESS
    session.started_at = now
    sq = SessionQuestion(
        session_id=session.id, question_id=first.question_id, order_index=1,
        is_followup=False, question_text=first.question_text, asked_at=now,
    )
    db.add(sq)
    db.commit()
    return StepResult(kind="question", status=session.status, question=_flow_question(sq, [sq], len(plan.items)))


def current_step(db: Session, session: InterviewSession) -> StepResult:
    if session.status == SessionStatus.CREATED:
        raise FlowError("The interview has not started yet")
    if session.status != SessionStatus.IN_PROGRESS:
        return StepResult(kind="finished", status=session.status, question=None)
    sqs = _load(db, session.id)
    pending = _pending(sqs)
    if pending is None:
        raise FlowError("There is no open question")
    kind = "followup" if pending.is_followup else "question"
    return StepResult(kind=kind, status=session.status, question=_flow_question(pending, sqs, len(_plan(db, session).items)))


def submit_answer(db: Session, session: InterviewSession, text: str, time_up: bool = False, defer: bool = False,
                  audio_secs: float = 0.0) -> StepResult:
    if session.status != SessionStatus.IN_PROGRESS:
        raise FlowError("The interview is not in progress")

    sqs = _load(db, session.id)
    current = _pending(sqs)
    if current is None:
        raise FlowError("There is no open question")

    transcript = (text or "").strip()
    if is_non_answer(transcript):
        transcript = ""  # stored as no answer, so the report counts it as skipped
    now = _now()
    if current.answer is None:
        current.answer = CandidateAnswer(transcript=transcript, answered_at=now)
    else:  # an earlier evaluation attempt failed: allow re-sending
        current.answer.transcript = transcript
        current.answer.answered_at = now
    db.commit()  # the answer is stored even if the evaluation below fails

    cfg = session.config
    chain = _thread(current, sqs)
    parent = chain[-2] if len(chain) > 1 else None
    base = chain[0]
    q = base.question
    followups_left = max(0, cfg.max_followups - (len(chain) - 1))
    earlier = [{"question": s.question_text, "answer": ((s.answer.transcript if s.answer else "") or "")[:600]} for s in chain[:-1]]

    eval_kwargs = dict(
        role=cfg.job_role.name,
        level=cfg.level.value,
        difficulty=(q.difficulty if q and q.difficulty else "unrated"),
        domain=q.domain if q else None,
        question=current.question_text,
        answer=transcript,
        is_followup=current.is_followup,
        original_question=base.question_text if parent else None,
        original_answer=base.answer.transcript if parent and base.answer else None,
        thread=earlier,
        followups_left=followups_left,
    )
    # defer=True (live interview): a short call decides the follow-up now and the full evaluation runs in the background.
    deferred = False
    evaluation = None
    if (
        transcript and audio_secs >= 12 and len(transcript.split()) / audio_secs < STT_MIN_WORDS_PER_SEC
        and os.getenv("STT_DROP_CHECK", "on").strip().lower() != "off"
    ):  # long audio, very few words: speech-to-text probably dropped most of it, not the candidate's fault
        logging.getLogger(__name__).warning(
            "STT returned only %d words for %.1f s of audio: marking the answer unclear instead of scoring it.", len(transcript.split()), audio_secs)
        evaluation = Evaluation(
            score=0.0, answer_kind="unclear", model_name="rule:unclear", needs_followup=False, followup_question=None,
            reason="The speech could not be understood clearly enough to judge, so this answer was not scored.",
        )
    elif transcript and is_echo(current.question_text, transcript):  # the candidate only repeated the question: nothing to grade
        evaluation = Evaluation(
            score=0.0, answer_kind="no_attempt", model_name="rule:echo", needs_followup=False, followup_question=None,
            missing_points=["-10: The answer only repeated the question, no answer was given"],
            reason="The answer only repeated the question without adding anything, so all 10 marks were lost.",
        )
    if evaluation is None and defer and transcript and os.getenv("EVAL_SPLIT", "on").strip().lower() != "off":
        # no follow-up is possible after a follow-up answer: the decision call would change nothing, the full evaluation runs later
        no_followup_possible = (
            current.is_followup and followups_left == 0 and os.getenv("FAST_DB_PATH", "on").strip().lower() != "off"
        )
        evaluation = (
            Evaluation(score=5.0, answer_kind="partial", model_name="rule:pending")
            if (time_up or no_followup_possible) else quick_decision(**eval_kwargs)
        )
        deferred = evaluation is not None
    if evaluation is None:
        evaluation = evaluate_answer(**eval_kwargs)

    if len(transcript.split()) < MIN_FOLLOWUP_WORDS:  # a very short answer never gets a follow-up
        evaluation.needs_followup = False
        evaluation.followup_question = None

    if not str(evaluation.model_name).startswith("rule:"):
        usage_tracker.record(
            "llm", session_id=str(session.id),
            number=sum(1 for s in sqs if s.order_index < current.order_index) + 1,
            is_followup=bool(current.is_followup), model=evaluation.model_name,
            prompt_tokens=getattr(evaluation, "prompt_tokens", 0), completion_tokens=getattr(evaluation, "completion_tokens", 0),
            latency_ms=getattr(evaluation, "latency_ms", 0), attempts=getattr(evaluation, "attempts", 1),
            stage=("decision" if deferred else None),
        )

    # The LLM decides from the candidate's answer whether to probe again. Code only enforces the limit:
    # at most max_followups follow-ups for one main question.
    followup_text = None
    if (
        followups_left > 0
        and evaluation.needs_followup
        and evaluation.followup_question
        and (_hint_budget_ok(sqs) if getattr(evaluation, "is_hint", False) else _followup_budget_ok(sqs))
    ):
        followup_text = evaluation.followup_question

    current.evaluation = InterviewEvaluation(
        score=Decimal(str(evaluation.score)),
        covered_points=evaluation.covered_points,
        missing_points=evaluation.missing_points,
        needs_followup=followup_text is not None,
        followup_question=followup_text,
        reason=evaluation.reason,
        model_name=evaluation.model_name,
    )
    if deferred:
        current.result.answer_kind = evaluation.answer_kind
        current.result.evaluation_json = {"pending": True}
        db.commit()
        number = sum(1 for s in sqs if s.order_index < current.order_index) + 1
        background_eval.submit(session.id, _background_evaluate, current.id, session.id, eval_kwargs, number, bool(current.is_followup))
    if not deferred and evaluation.answer_kind == "unclear":  # the report leaves unclear answers out of the average
        current.result.answer_kind = "unclear"
        db.commit()
    eval_out = EvaluationOut(
        score=evaluation.score,
        covered_points=evaluation.covered_points,
        missing_points=evaluation.missing_points,
        reason=evaluation.reason,
        followup_asked=followup_text is not None,
    )

    streak = 0
    for s in reversed(sqs):
        if s.answer is None or s.is_followup:  # "I do not know" to a follow-up is normal: only main questions count
            continue
        said_nothing = not (s.answer.transcript or "").strip()
        unclear = getattr(getattr(s, "result", None), "answer_kind", None) == "unclear"  # speech was not understood: not the candidate's fault
        scored_zero = s.evaluation is not None and float(s.evaluation.score) <= 0 and not unclear  # the evaluator saw no real attempt
        if not (said_nothing or scored_zero):
            break
        streak += 1
    if streak >= NO_ANSWER_LIMIT:
        session.status = SessionStatus.COMPLETED
        session.ended_at = now
        db.commit()
        return StepResult(kind="finished", status=session.status, question=None, evaluation=eval_out, ended_reason="too_many_no_answers")

    if time_up:  # the interview time is over: this answer is the last one, no follow-up and no next question
        session.status = SessionStatus.COMPLETED
        session.ended_at = now
        db.commit()
        return StepResult(kind="finished", status=session.status, question=None, evaluation=eval_out, ended_reason="time_up")

    plan = _plan(db, session)
    total = len(plan.items)
    new_sq = None
    kind = "question"

    if followup_text:
        kind = "followup"
        new_sq = SessionQuestion(
            session_id=session.id, question_id=None, parent_id=current.id, order_index=len(sqs) + 1,
            is_followup=True, question_text=followup_text, asked_at=now,
        )
    else:
        asked = {s.question_id for s in sqs if not s.is_followup and s.question_id is not None}
        item = next_planned(plan, asked)
        if item is not None:
            new_sq = SessionQuestion(
                session_id=session.id, question_id=item.question_id, order_index=len(sqs) + 1,
                is_followup=False, question_text=item.question_text, asked_at=now,
            )

    if new_sq is None:
        session.status = SessionStatus.COMPLETED
        session.ended_at = now
        db.commit()
        return StepResult(kind="finished", status=session.status, question=None, evaluation=eval_out)

    db.add(new_sq)
    db.commit()
    sqs.append(new_sq)
    ack = ""
    if (
        kind == "question" and getattr(evaluation, "answer_kind", None) in ("wrong", "no_attempt", "too_short")
        and not str(getattr(evaluation, "model_name", "") or "").startswith("rule:")
    ):  # a weak or wrong answer: a short neutral acknowledgement, then the next DB question as it is
        ack = ACKNOWLEDGEMENTS_WRONG[number % len(ACKNOWLEDGEMENTS_WRONG)] + " "
    return StepResult(
        kind=kind, status=session.status, question=_flow_question(new_sq, sqs, total, ack), evaluation=eval_out
    )


def peek_next_question(db: Session, session: InterviewSession) -> str | None:
    """Text of the next DB question when it is already certain (the open question is a follow-up and no further follow-up is
    allowed). Reads only, changes nothing. None means: not certain, or nothing is left to ask."""
    if session.status != SessionStatus.IN_PROGRESS:
        return None
    sqs = _load(db, session.id)
    current = _pending(sqs)
    if current is None or not current.is_followup:
        return None
    chain = _thread(current, sqs)
    if max(0, session.config.max_followups - (len(chain) - 1)) > 0:
        return None
    asked = {s.question_id for s in sqs if not s.is_followup and s.question_id is not None}
    item = next_planned(_plan(db, session), asked)
    return item.question_text if item is not None else None


def _is_unclear(sq) -> bool:
    return getattr(getattr(sq, "result", None), "answer_kind", None) == "unclear"


def build_log(db: Session, session: InterviewSession) -> list[LogItem]:
    sqs = _load(db, session.id)
    by_id = {s.id: s for s in sqs}

    def root_id(s):
        while s.is_followup and s.parent_id in by_id:
            s = by_id[s.parent_id]
        return s.id

    followups_of: dict = {}
    for s in sqs:
        if s.is_followup:
            followups_of.setdefault(root_id(s), []).append(s)
    items: list[LogItem] = []
    for s in sqs:
        ev = s.evaluation
        final = None
        unclear = _is_unclear(s)  # unclear speech: no score, left out of the average
        if not s.is_followup and ev is not None and not unclear:
            fu_scores = [float(f.evaluation.score) for f in followups_of.get(s.id, []) if f.evaluation is not None and not _is_unclear(f)]
            final = combined_score(float(ev.score), fu_scores)
            if any(_is_retry(f, by_id) for f in followups_of.get(s.id, [])):  # needed a hint: capped
                final = round(min(final, max(float(ev.score), HINT_MAX_SCORE)), 2)
        items.append(LogItem(
            order=s.order_index,
            is_followup=s.is_followup,
            question=s.question_text,
            answer=s.answer.transcript if s.answer else None,
            score=float(ev.score) if (ev and not unclear) else None,
            covered_points=list(ev.covered_points or []) if ev else [],
            missing_points=list(ev.missing_points or []) if ev else [],
            reason=ev.reason if ev else None,
            final_score=final,
            level=_sq_level(s, by_id),
        ))
    return items


# ---- evaluation in the background (see apply_split_eval.py) ----
def _apply_full_evaluation(row, ev) -> None:
    """Writes the real score and reasons. The follow-up decision already taken stays as it is."""
    row.score = Decimal(str(ev.score))
    row.answer_kind = ev.answer_kind
    row.covered_points = ev.covered_points
    row.missing_points = ev.missing_points
    row.reason = ev.reason
    row.model_name = ev.model_name
    row.evaluation_json = None


def _record_llm(session_id, number, is_followup, ev) -> None:
    if not str(ev.model_name).startswith("rule:"):
        usage_tracker.record(
            "llm", session_id=str(session_id), number=number, is_followup=bool(is_followup), model=ev.model_name,
            prompt_tokens=getattr(ev, "prompt_tokens", 0), completion_tokens=getattr(ev, "completion_tokens", 0),
            latency_ms=getattr(ev, "latency_ms", 0), attempts=getattr(ev, "attempts", 1), stage="background",
        )


def _background_evaluate(sq_id, session_id, kwargs, number, is_followup) -> None:
    ev = evaluate_answer(**kwargs)
    with SessionLocal() as db2:
        sq = db2.get(SessionQuestion, sq_id)
        if sq is None or sq.result is None:
            return
        _apply_full_evaluation(sq.result, ev)
        db2.commit()
    _record_llm(session_id, number, is_followup, ev)


def _eval_kwargs(session, sqs, current) -> dict:
    cfg = session.config
    chain = _thread(current, sqs)
    parent = chain[-2] if len(chain) > 1 else None
    base = chain[0]
    q = base.question
    return dict(
        role=cfg.job_role.name, level=cfg.level.value,
        difficulty=(q.difficulty if q and q.difficulty else "unrated"), domain=q.domain if q else None,
        question=current.question_text, answer=((current.result.transcript if current.result else "") or ""),
        is_followup=current.is_followup,
        original_question=base.question_text if parent else None,
        original_answer=base.answer.transcript if parent and base.answer else None,
        thread=[{"question": s.question_text, "answer": ((s.answer.transcript if s.answer else "") or "")[:600]} for s in chain[:-1]],
        followups_left=max(0, cfg.max_followups - (len(chain) - 1)),
    )


def complete_pending_evaluations(db: Session, session) -> int:
    """Waits for the background evaluations of this interview and repeats any that did not finish. Returns how many it repeated."""
    background_eval.wait(session.id)
    db.expire_all()
    sqs = _load(db, session.id)
    repeated = 0
    for sq in sqs:
        row = sq.result
        if row is None or not isinstance(row.evaluation_json, dict) or not row.evaluation_json.get("pending"):
            continue
        try:
            ev = evaluate_answer(**_eval_kwargs(session, sqs, sq))
        except Exception:
            logging.getLogger(__name__).exception("Could not repeat a background evaluation")
            continue
        _apply_full_evaluation(row, ev)
        _record_llm(session.id, sum(1 for s in sqs if s.order_index < sq.order_index) + 1, sq.is_followup, ev)
        repeated += 1
    if repeated:
        db.commit()
    return repeated

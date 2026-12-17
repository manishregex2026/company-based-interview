"""Builds the interview report from the interview log. Pure rules, no LLM, so a report is reproducible."""
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models.interview_runtime import InterviewReport
from backend.schemas.flow import LogItem
from backend.schemas.report import FollowupResult, QuestionResult, ReportBody, ReportOut
from backend.services.interview_engine import build_log, complete_pending_evaluations

RECOMMEND_MIN = 7.0
MAYBE_MIN = 5.0
STRENGTH_MIN = 6.0
WEAKNESS_MAX = 9.0  # answers below this score contribute their biggest gaps to "Areas to improve"
MAX_POINTS = 5
MIN_ANSWERED_RATIO = 0.5


def _gap_texts(points: list[str]) -> list[str]:
    """The two biggest gaps of one answer, without the \"-1.2:\" marks prefix."""
    import re
    return [re.sub(r"^-\d+(\.\d+)?:\s*", "", p).strip() for p in (points or [])][:2]


def _unique(points: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for point in points:
        key = point.strip().lower()
        if key and key not in seen:
            seen.add(key)
            result.append(point.strip())
    return result[:MAX_POINTS]


_HINT_CAP = 7.5  # keep equal to HINT_MAX_SCORE in interview_engine.py


def summarize(log: list[LogItem], planned: int) -> ReportBody:
    """Turn the ordered interview log into report numbers."""
    questions: list[QuestionResult] = []
    position = 0  # live question number: follow-ups count too
    lifts: list = []  # [question result, score of the first answer, needed a hint]
    for item in log:
        position += 1
        if item.is_followup:
            if questions:
                questions[-1].had_followup = True
                if lifts and lifts[-1][0] is questions[-1] and (item.question or "").startswith("Here is a hint:"):
                    lifts[-1][2] = True
                questions[-1].followup_numbers.append(position)
                questions[-1].followups.append(FollowupResult(
                    number=position, question=item.question, answer=item.answer,
                    answered=bool((item.answer or "").strip()), score=item.score,
                    covered_points=item.covered_points, missing_points=item.missing_points, reason=item.reason,
                ))
            continue
        questions.append(
            QuestionResult(
                number=position,
                question=item.question,
                answer=item.answer,
                answered=bool((item.answer or "").strip()),
                score=item.final_score,
                had_followup=False,
                level=item.level,
                covered_points=item.covered_points,
                missing_points=item.missing_points,
                reason=item.reason,
            )
        )
        lifts.append([questions[-1], item.score, False])

    for q, first, hinted in lifts:  # say what the follow-up did to the score
        if q.score is None or first is None or abs(q.score - first) < 0.1:
            continue
        if hinted:  # "capped" only when the hint cap (HINT_MAX_SCORE in interview_engine.py) really decided the score
            capped = abs(q.score - max(first, _HINT_CAP)) < 0.06
            note = (f"A hint was needed: first answer {first:g}, final capped at {q.score:g}." if capped
                    else f"A hint was needed: first answer {first:g}, final {q.score:g}.")
        else:
            note = f"Follow-up effect: first answer {first:g}, final {q.score:g}."
        q.reason = ((q.reason or "").rstrip() + " " + note).strip()

    asked = len(questions)
    answered = sum(1 for q in questions if q.answered)
    scored = [q.score for q in questions if q.score is not None]
    overall = round(sum(scored) / len(scored), 1) if scored else 0.0

    strengths = _unique([p for q in questions if q.score is not None and q.score >= STRENGTH_MIN for p in q.covered_points])
    weaknesses = _unique(
        [p for q in questions if q.answered and q.score is not None and q.score < WEAKNESS_MAX for p in _gap_texts(q.missing_points)]
    )

    evidence = sum(1 for q in questions if q.answered and q.score is not None)  # unclear answers carry no score
    if evidence == 0 or evidence < asked * MIN_ANSWERED_RATIO:
        recommendation = "insufficient_data"
    elif overall >= RECOMMEND_MIN:
        recommendation = "recommended"
    elif overall >= MAYBE_MIN:
        recommendation = "maybe"
    else:
        recommendation = "not_recommended"

    return ReportBody(
        overall_score=overall,
        overall_percent=round(overall * 10, 1),
        recommendation=recommendation,
        questions_planned=max(planned, asked),
        questions_asked=asked,
        answered=answered,
        skipped=asked - answered,
        strengths=strengths,
        weaknesses=weaknesses,
        questions=questions,
    )


def build_report(db: Session, session) -> ReportOut:
    complete_pending_evaluations(db, session)  # waits for the background evaluations
    planned = getattr(getattr(session, "config", None), "num_questions", None) or 0
    body = summarize(build_log(db, session), planned)
    return ReportOut(
        session_id=session.id,
        status=session.status,
        started_at=session.started_at,
        ended_at=session.ended_at,
        **body.model_dump(),
    )


def _summary(report: ReportOut) -> str:
    return (
        f"Answered {report.answered} of {report.questions_asked} questions asked. "
        f"Overall score {report.overall_score}/10. "
        f"Recommendation: {report.recommendation}."
    )


def _topic_scores(report: ReportOut) -> dict:
    return {"by_question": [{"number": q.number, "question": q.question, "score": q.score} for q in report.questions]}


def save_report(db: Session, session, report: ReportOut) -> InterviewReport:
    """Insert or update the stored report row of this interview (one row per interview)."""
    values = {
        "overall_score": Decimal(str(report.overall_score)),
        "topic_scores": _topic_scores(report),
        "strengths": report.strengths,
        "weaknesses": report.weaknesses,
        "summary": _summary(report),
        "recommendation": report.recommendation,
    }
    row = db.scalar(select(InterviewReport).where(InterviewReport.session_id == session.id))
    if row is None:
        row = InterviewReport(session_id=session.id, **values)
        db.add(row)
    else:
        for key, value in values.items():
            setattr(row, key, value)
    db.commit()
    return row


def list_reports(db: Session, limit: int = 50) -> list[InterviewReport]:
    stmt = select(InterviewReport).order_by(InterviewReport.created_at.desc()).limit(limit)
    return list(db.scalars(stmt))

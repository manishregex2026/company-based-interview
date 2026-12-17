import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, Numeric, String, Text, Uuid, event
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.database.base import Base, CreatedAtMixin
from backend.models.interview_setup import InterviewSession
from backend.models.question_bank import Question

JSONType = JSON


class SessionQuestion(CreatedAtMixin, Base):
    """A question asked in an interview (cb_interview_questions). Follow-ups point to their parent."""

    __tablename__ = "cb_interview_questions"

    id: Mapped[uuid.UUID] = mapped_column("cb_interview_question_id", Uuid, primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(
        "cb_interview_id", ForeignKey("cb_interviews.cb_interview_id", ondelete="CASCADE"), index=True
    )
    question_id: Mapped[uuid.UUID | None] = mapped_column(
        "cb_question_id", ForeignKey("cb_questions.cb_question_id", ondelete="SET NULL"), index=True
    )
    # In the database parent_id + cb_interview_id is a composite foreign key (a parent is in the same interview).
    parent_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    order_index: Mapped[int] = mapped_column(Integer)
    is_followup: Mapped[bool] = mapped_column(Boolean, default=False)
    question_text: Mapped[str] = mapped_column(Text)
    level: Mapped[int | None] = mapped_column(Integer)
    asked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    session: Mapped[InterviewSession] = relationship()
    question: Mapped[Question | None] = relationship()
    result: Mapped["InterviewResult | None"] = relationship(
        back_populates="session_question", uselist=False, cascade="all, delete-orphan"
    )

    # The answer and its evaluation are one row (cb_interview_results). These two names keep the old code working:
    # `answer` is the row once the candidate has answered, `evaluation` is the same row once it has a score.
    @property
    def answer(self) -> "InterviewResult | None":
        return self.result

    @answer.setter
    def answer(self, value) -> None:
        if value is None or self.result is None:
            self.result = value
        else:
            self.result.transcript = value.transcript
            self.result.answered_at = value.answered_at

    @property
    def evaluation(self) -> "InterviewResult | None":
        r = self.result
        return r if r is not None and r.score is not None else None

    @evaluation.setter
    def evaluation(self, value) -> None:
        if value is None:
            if self.result is not None:
                self.result.score = None
            return
        if self.result is None:
            self.result = value
            return
        for field in ("score", "covered_points", "missing_points", "needs_followup",
                      "followup_question", "reason", "model_name"):
            setattr(self.result, field, getattr(value, field))


class InterviewResult(CreatedAtMixin, Base):
    """The candidate's answer and how it was scored, one row per asked question (cb_interview_results)."""

    __tablename__ = "cb_interview_results"

    id: Mapped[uuid.UUID] = mapped_column("cb_interview_result_id", Uuid, primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(
        "cb_interview_id", ForeignKey("cb_interviews.cb_interview_id", ondelete="CASCADE"), index=True
    )
    session_question_id: Mapped[uuid.UUID] = mapped_column(
        "cb_interview_question_id",
        ForeignKey("cb_interview_questions.cb_interview_question_id", ondelete="CASCADE"),
        unique=True,
    )
    result_number: Mapped[int] = mapped_column(Integer)
    transcript: Mapped[str | None] = mapped_column("user_answer", Text)
    duration_sec: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    score: Mapped[Decimal | None] = mapped_column(Numeric(4, 2))
    answer_kind: Mapped[str | None] = mapped_column(String(30))
    covered_points: Mapped[list | None] = mapped_column(JSONType)
    missing_points: Mapped[list | None] = mapped_column(JSONType)
    needs_followup: Mapped[bool] = mapped_column(Boolean, default=False)
    followup_question: Mapped[str | None] = mapped_column(Text)
    reason: Mapped[str | None] = mapped_column(Text)
    evaluation_json: Mapped[dict | None] = mapped_column(JSONType)
    model_name: Mapped[str | None] = mapped_column(String(80))
    topic: Mapped[str | None] = mapped_column(String(255))
    real_latency_ms: Mapped[int | None] = mapped_column(Integer)

    session_question: Mapped[SessionQuestion] = relationship(back_populates="result")


@event.listens_for(InterviewResult, "before_insert")
def _fill_result_links(mapper, connection, target) -> None:
    """The interview id and the number come from the question, so the code never has to set them."""
    sq = target.session_question
    if sq is not None:
        if target.session_id is None:
            target.session_id = sq.session_id
        if target.result_number is None:
            target.result_number = sq.order_index


# Old names. Answer and evaluation are the same row now.
CandidateAnswer = InterviewResult
InterviewEvaluation = InterviewResult


class InterviewReport(CreatedAtMixin, Base):
    __tablename__ = "cb_interview_reports"

    id: Mapped[uuid.UUID] = mapped_column("cb_interview_report_id", Uuid, primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(
        "cb_interview_id", ForeignKey("cb_interviews.cb_interview_id", ondelete="CASCADE"), unique=True
    )
    overall_score: Mapped[Decimal] = mapped_column(Numeric(4, 2))
    topic_scores: Mapped[dict | None] = mapped_column(JSONType)
    strengths: Mapped[list | None] = mapped_column(JSONType)
    weaknesses: Mapped[list | None] = mapped_column(JSONType)
    summary: Mapped[str | None] = mapped_column(Text)
    recommendation: Mapped[str | None] = mapped_column(String(40))
    reply_latency: Mapped[dict | None] = mapped_column(JSONType)

    session: Mapped[InterviewSession] = relationship()


class ClosingNote(CreatedAtMixin, Base):
    """What the candidate said when the interviewer asked "do you have any questions for us?"."""

    __tablename__ = "cb_closing_notes"

    id: Mapped[uuid.UUID] = mapped_column("cb_closing_note_id", Uuid, primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(
        "cb_interview_id", ForeignKey("cb_interviews.cb_interview_id", ondelete="CASCADE"), index=True
    )
    text: Mapped[str] = mapped_column(Text)

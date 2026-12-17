import uuid
from typing import Literal

from pydantic import BaseModel, Field

from backend.models.enums import SessionStatus


class AnswerRequest(BaseModel):
    text: str = Field(default="", max_length=5000)


class FlowQuestion(BaseModel):
    session_question_id: uuid.UUID
    number: int
    total: int
    text: str
    is_followup: bool
    level: int | None = None


class EvaluationOut(BaseModel):
    score: float
    covered_points: list[str]
    missing_points: list[str]
    reason: str | None
    followup_asked: bool


class StepResult(BaseModel):
    kind: Literal["question", "followup", "finished"]
    status: SessionStatus
    question: FlowQuestion | None
    evaluation: EvaluationOut | None = None  # only filled when DEBUG=true
    ended_reason: str | None = None  # set when the interview was ended early


class LogItem(BaseModel):
    order: int
    is_followup: bool
    question: str
    answer: str | None
    score: float | None
    covered_points: list[str]
    missing_points: list[str]
    reason: str | None
    final_score: float | None  # original questions only: 40% original + 60% follow-up
    level: int | None = None

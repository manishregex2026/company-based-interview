import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

from backend.models.enums import SessionStatus


class FollowupResult(BaseModel):
    number: int
    question: str
    answer: str | None = None
    answered: bool
    score: float | None = None
    covered_points: list[str] = []
    missing_points: list[str] = []
    reason: str | None = None


class QuestionResult(BaseModel):
    number: int
    question: str
    answered: bool
    score: float | None  # final score: 40% original + 60% follow-up when a follow-up was asked
    had_followup: bool
    followup_numbers: list[int] = []  # live numbers of the follow-up questions asked for this question
    covered_points: list[str]
    missing_points: list[str]
    reason: str | None
    answer: str | None = None  # what the candidate said to the main question
    level: int | None = None  # question level 1..6 (None when the question has no level)
    followups: list[FollowupResult] = []


class ReportBody(BaseModel):
    overall_score: float  # 0 to 10
    overall_percent: float
    recommendation: Literal["recommended", "maybe", "not_recommended", "insufficient_data"]
    questions_planned: int
    questions_asked: int
    answered: int
    skipped: int
    strengths: list[str]
    weaknesses: list[str]
    questions: list[QuestionResult]


class ReportOut(ReportBody):
    session_id: uuid.UUID
    status: SessionStatus
    started_at: datetime | None
    ended_at: datetime | None


class ReportSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    session_id: uuid.UUID
    overall_score: float
    recommendation: str | None
    summary: str | None
    created_at: datetime

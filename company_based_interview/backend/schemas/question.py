import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, Field, model_validator

from backend.models.enums import Difficulty, QuestionStatus


class QuestionOut(BaseModel):
    id: uuid.UUID
    question_text: str
    domain: str | None
    difficulty: str | None = None
    level: int | None = None
    status: QuestionStatus
    round: str | None
    leadership_principle: str | None
    source_page: int | None
    rejection_reason: str | None
    roles: list[str]
    created_at: datetime


class QuestionPage(BaseModel):
    items: list[QuestionOut]
    total: int
    limit: int
    offset: int


class QuestionSummary(BaseModel):
    total: int
    by_status: dict[str, int]
    by_level: dict[str, int] = {}


class QuestionUpdate(BaseModel):
    question_text: str | None = Field(default=None, min_length=10, max_length=2000)
    domain: str | None = Field(default=None, max_length=120)
    level: int | None = Field(default=None, ge=1, le=6)
    round: str | None = Field(default=None, max_length=30)


class RejectRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


class BulkApproveRequest(BaseModel):
    ids: list[uuid.UUID] | None = Field(default=None, max_length=500)
    all_pending: bool = False
    role_code: str | None = Field(default=None, max_length=100)

    @model_validator(mode="after")
    def _need_target(self):
        if not self.ids and not self.all_pending:
            raise ValueError("Provide ids, or set all_pending=true")
        return self


class BulkApproveResult(BaseModel):
    approved: int


class RoleOut(BaseModel):
    id: uuid.UUID
    name: str
    code: str | None
    band: str | None
    level: str | None
    ctc_min_lpa: Decimal | None
    ctc_max_lpa: Decimal | None
    experience: str | None
    experience_min_years: float | None = None
    experience_max_years: float | None = None
    is_active: bool
    questions_total: int
    questions_approved: int
    questions_pending: int
    questions_rejected: int


class RoleUpdate(BaseModel):
    """Only the fields that are sent are changed. Send null to clear a package or experience."""

    is_active: bool | None = None
    ctc_min_lpa: Decimal | None = Field(default=None, gt=0, le=1000)
    ctc_max_lpa: Decimal | None = Field(default=None, gt=0, le=1000)
    experience_min_years: Decimal | None = Field(default=None, ge=0, le=50)
    experience_max_years: Decimal | None = Field(default=None, ge=0, le=50)

    @model_validator(mode="after")
    def _ranges(self):
        if (self.ctc_min_lpa is None) != (self.ctc_max_lpa is None):
            raise ValueError("Send both ctc_min_lpa and ctc_max_lpa, or neither")
        if self.ctc_min_lpa is not None and self.ctc_min_lpa > self.ctc_max_lpa:
            raise ValueError("ctc_min_lpa must not be greater than ctc_max_lpa")
        if self.experience_min_years is None and self.experience_max_years is not None:
            raise ValueError("Send experience_min_years together with experience_max_years")
        if (self.experience_min_years is not None and self.experience_max_years is not None
                and self.experience_min_years > self.experience_max_years):
            raise ValueError("experience_min_years must not be greater than experience_max_years")
        return self

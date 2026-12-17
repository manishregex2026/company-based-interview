import re
import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, Field, field_validator, model_validator

from backend.models.enums import Level, SessionStatus
from backend.schemas.package import MixOut

_PROFILE_RE = re.compile(r"^[A-Za-z0-9_\-]+$")


class SetupRequest(BaseModel):
    candidate_profile_id: str = Field(min_length=1, max_length=64)
    job_role_id: uuid.UUID
    # Both are optional. The company package or experience for the role wins when it is set.
    experience_years: Decimal | None = Field(default=None, ge=0, le=50)
    expected_package_lpa: Decimal | None = Field(default=None, gt=0, le=1000)
    duration_minutes: int = Field(ge=5, le=90)
    num_questions: int | None = Field(default=None, ge=1, le=50)
    camera_ok: bool = True  # kept for older clients, the interview is voice only
    mic_ok: bool
    # Optional package range the candidate wants (defaults to the company offer). Decides the question levels.
    package_min_lpa: Decimal | None = Field(default=None, gt=0, le=1000)
    package_max_lpa: Decimal | None = Field(default=None, gt=0, le=1000)

    @field_validator("candidate_profile_id")
    @classmethod
    def _profile_chars(cls, v: str) -> str:
        if not _PROFILE_RE.match(v):
            raise ValueError("candidate_profile_id may only contain letters, digits, '-' and '_'")
        return v

    @model_validator(mode="after")
    def _devices(self):
        if not self.mic_ok:
            raise ValueError("The microphone check must pass")
        if (self.package_min_lpa is None) != (self.package_max_lpa is None):
            raise ValueError("Send both package_min_lpa and package_max_lpa, or neither")
        if self.package_min_lpa is not None and self.package_min_lpa > self.package_max_lpa:
            raise ValueError("package_min_lpa must not be greater than package_max_lpa")
        return self


class InterviewOut(BaseModel):
    session_id: uuid.UUID
    config_id: uuid.UUID
    candidate_profile_id: str
    status: SessionStatus
    role_id: uuid.UUID
    role: str
    level: Level
    package: str | None
    expected_package_lpa: float
    target_package_lpa: float
    experience_years: float
    duration_minutes: int
    num_questions: int
    max_followups: int
    mix: MixOut
    created_at: datetime
    started_at: datetime | None
    notes: list[str] = []

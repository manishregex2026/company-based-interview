import uuid
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from backend.models.enums import Level


class PackageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    min_package_lpa: Decimal
    max_package_lpa: Decimal
    level: Level
    easy_pct: int
    medium_pct: int
    hard_pct: int
    is_active: bool


class PreviewRequest(BaseModel):
    job_role_id: uuid.UUID
    expected_package_lpa: Decimal | None = Field(default=None, gt=0, le=1000)
    experience_years: Decimal | None = Field(default=None, ge=0, le=50)
    num_questions: int = Field(default=10, ge=1, le=1000)
    package_min_lpa: Decimal | None = Field(default=None, gt=0, le=1000)
    package_max_lpa: Decimal | None = Field(default=None, gt=0, le=1000)


class MixOut(BaseModel):
    easy: int
    medium: int
    hard: int


class PreviewResponse(BaseModel):
    role: str
    role_ctc_min_lpa: float | None
    role_ctc_max_lpa: float | None
    expected_package_lpa: float
    target_package_lpa: float
    package: str
    level: Level
    base_mix: MixOut
    experience_shift_steps: int
    final_mix: MixOut
    requested_questions: int
    effective_questions: int
    target_counts: MixOut
    approved_pool: MixOut
    max_questions: int
    notes: list[str]
    levels: list[int] = Field(default_factory=list)
    level_source: str = ""
    resolved_experience_years: float = 0.0

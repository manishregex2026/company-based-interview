import uuid

from pydantic import BaseModel

from backend.schemas.package import MixOut


class PlanItem(BaseModel):
    order: int
    question_id: uuid.UUID
    question_text: str
    difficulty: str | None = None
    level: int | None = None
    domain: str | None
    round: str | None


class PlanOut(BaseModel):
    role_id: uuid.UUID
    seed: int
    requested: MixOut
    actual: MixOut
    items: list[PlanItem]
    notes: list[str]

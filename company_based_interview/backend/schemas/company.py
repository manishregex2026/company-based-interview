import uuid

from pydantic import BaseModel, Field


class CompanyOut(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    is_active: bool
    roles: int  # active roles
    questions_total: int
    questions_approved: int
    questions_pending: int
    roles_total: int = 0  # active and inactive
    documents: int = 0
    interviews: int = 0
    created_at: str | None = None


class CompanyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class CompanyUpdate(BaseModel):
    is_active: bool | None = None
    name: str | None = Field(default=None, min_length=1, max_length=120)


class ImportResult(BaseModel):
    parsed_roles: int
    raw_questions: int
    duplicates_skipped: int
    unique_questions: int
    roles_created: int
    roles_updated: int
    questions_added: int
    questions_existing: int
    links_added: int
    levels_classified: int = 0
    unknown_roles: list[str]

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from backend.models.enums import DocumentStatus


class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    original_filename: str
    file_size_bytes: int
    page_count: int | None
    status: DocumentStatus
    created_at: datetime
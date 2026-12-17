import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Column,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Table,
    Text,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.database.base import Base, CreatedAtMixin
from backend.models.enums import Difficulty, DocumentStatus, JobStatus, QuestionStatus


def _status_enum(enum_cls, length: int = 20):
    """Stored as plain varchar (the cb_* tables have no database enum types)."""
    return Enum(enum_cls, native_enum=False, length=length, values_callable=lambda e: [m.value for m in e])


def _pk(column_name: str):
    """The Python attribute stays `id`; the database column is cb_<table>_id."""
    return mapped_column(column_name, Uuid, primary_key=True, default=uuid.uuid4)


# Python names stay question_id / job_role_id (key=...), database columns are cb_*.
question_job_roles = Table(
    "cb_question_roles",
    Base.metadata,
    Column("cb_question_id", Uuid, ForeignKey("cb_questions.cb_question_id", ondelete="CASCADE"),
           primary_key=True, key="question_id"),
    Column("cb_job_role_id", Uuid, ForeignKey("cb_job_roles.cb_job_role_id", ondelete="CASCADE"),
           primary_key=True, key="job_role_id"),
)


class Company(CreatedAtMixin, Base):
    __tablename__ = "cb_companies"

    id: Mapped[uuid.UUID] = _pk("cb_company_id")
    name: Mapped[str] = mapped_column(String(120), unique=True)
    slug: Mapped[str] = mapped_column(String(60), unique=True)
    is_active: Mapped[bool] = mapped_column(default=True)


class Document(CreatedAtMixin, Base):
    __tablename__ = "cb_documents"

    id: Mapped[uuid.UUID] = _pk("cb_document_id")
    company_id: Mapped[uuid.UUID | None] = mapped_column(
        "cb_company_id", ForeignKey("cb_companies.cb_company_id"), index=True
    )
    original_filename: Mapped[str] = mapped_column(String(255))
    stored_path: Mapped[str] = mapped_column(String(500))
    file_size_bytes: Mapped[int] = mapped_column(Integer)
    page_count: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[DocumentStatus] = mapped_column(_status_enum(DocumentStatus), default=DocumentStatus.UPLOADED)

    extraction_jobs: Mapped[list["ExtractionJob"]] = relationship(
        back_populates="document", cascade="all, delete-orphan"
    )
    questions: Mapped[list["Question"]] = relationship(back_populates="document")


class ExtractionJob(CreatedAtMixin, Base):
    __tablename__ = "cb_extraction_jobs"

    id: Mapped[uuid.UUID] = _pk("cb_extraction_job_id")
    document_id: Mapped[uuid.UUID] = mapped_column(
        "cb_document_id", ForeignKey("cb_documents.cb_document_id", ondelete="CASCADE"), index=True
    )
    status: Mapped[JobStatus] = mapped_column(_status_enum(JobStatus), default=JobStatus.QUEUED)
    total_chunks: Mapped[int] = mapped_column(Integer, default=0)
    processed_chunks: Mapped[int] = mapped_column(Integer, default=0)
    questions_found: Mapped[int] = mapped_column(Integer, default=0)
    error_message: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    document: Mapped[Document] = relationship(back_populates="extraction_jobs")


class JobRole(CreatedAtMixin, Base):
    __tablename__ = "cb_job_roles"

    id: Mapped[uuid.UUID] = _pk("cb_job_role_id")
    company_id: Mapped[uuid.UUID] = mapped_column(
        "cb_company_id", ForeignKey("cb_companies.cb_company_id"), index=True
    )
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(default=True)
    code: Mapped[str | None] = mapped_column(String(100))
    band: Mapped[str | None] = mapped_column(String(20))
    level: Mapped[str | None] = mapped_column(String(120))
    ctc_text: Mapped[str | None] = mapped_column(String(120))
    ctc_min_lpa: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    ctc_max_lpa: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    details: Mapped[dict | None] = mapped_column(JSON)

    company: Mapped["Company"] = relationship()

    questions: Mapped[list["Question"]] = relationship(
        secondary=question_job_roles, back_populates="job_roles"
    )


class Question(CreatedAtMixin, Base):
    __tablename__ = "cb_questions"

    id: Mapped[uuid.UUID] = _pk("cb_question_id")
    document_id: Mapped[uuid.UUID | None] = mapped_column(
        "cb_document_id", ForeignKey("cb_documents.cb_document_id", ondelete="SET NULL"), index=True
    )
    extraction_job_id: Mapped[uuid.UUID | None] = mapped_column(
        "cb_extraction_job_id", ForeignKey("cb_extraction_jobs.cb_extraction_job_id", ondelete="SET NULL")
    )
    company_id: Mapped[uuid.UUID] = mapped_column(
        "cb_company_id", ForeignKey("cb_companies.cb_company_id"), index=True
    )
    question_text: Mapped[str] = mapped_column(Text)
    ideal_answer: Mapped[str | None] = mapped_column(Text)
    domain: Mapped[str | None] = mapped_column(String(120), index=True)  # optional
    round: Mapped[str | None] = mapped_column(String(30))
    leadership_principle: Mapped[str | None] = mapped_column(String(100))
    difficulty: Mapped[str | None] = mapped_column(String(10))  # "L1".."L6", the same as level
    status: Mapped[QuestionStatus] = mapped_column(_status_enum(QuestionStatus), default=QuestionStatus.PENDING)
    # 1..6 (L1..L6). Difficulty is derived from it. None until classified.
    level: Mapped[int | None] = mapped_column(Integer)
    source_page: Mapped[int | None] = mapped_column(Integer)
    text_hash: Mapped[str] = mapped_column(String(64), index=True)
    rejection_reason: Mapped[str | None] = mapped_column(Text)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    document: Mapped[Document | None] = relationship(back_populates="questions")
    job_roles: Mapped[list[JobRole]] = relationship(
        secondary=question_job_roles, back_populates="questions"
    )

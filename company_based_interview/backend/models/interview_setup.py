import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import DateTime, Enum, ForeignKey, Integer, Numeric, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.database.base import Base, CreatedAtMixin
from backend.models.enums import Level, SessionStatus
from backend.models.question_bank import JobRole


def _enum(enum_cls, length: int = 20):
    """Stored as plain varchar: the cb_* tables have no database enum types."""
    return Enum(enum_cls, native_enum=False, length=length, values_callable=lambda e: [m.value for m in e])


class PackageConfig(CreatedAtMixin, Base):
    """Package range -> level -> difficulty mix (percent)."""

    __tablename__ = "cb_package_configs"

    id: Mapped[uuid.UUID] = mapped_column("cb_package_config_id", Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    min_package_lpa: Mapped[Decimal] = mapped_column(Numeric(6, 2))
    max_package_lpa: Mapped[Decimal] = mapped_column(Numeric(6, 2))
    level: Mapped[Level] = mapped_column(_enum(Level))
    easy_pct: Mapped[int] = mapped_column(Integer)
    medium_pct: Mapped[int] = mapped_column(Integer)
    hard_pct: Mapped[int] = mapped_column(Integer)
    is_active: Mapped[bool] = mapped_column(default=True)


class InterviewSession(CreatedAtMixin, Base):
    """One interview. Table cb_interviews is the centre of the interview side of the database.

    The old Python names are kept: candidate_profile_id is the column user_id, config / config_id / seed
    come from the settings row in cb_interview_configs.
    """

    __tablename__ = "cb_interviews"

    id: Mapped[uuid.UUID] = mapped_column("cb_interview_id", Uuid, primary_key=True, default=uuid.uuid4)
    candidate_profile_id: Mapped[str] = mapped_column("user_id", String(64), index=True)
    company_id: Mapped[uuid.UUID] = mapped_column(
        "cb_company_id", ForeignKey("cb_companies.cb_company_id"), index=True
    )
    job_role_id: Mapped[uuid.UUID] = mapped_column(
        "cb_job_role_id", ForeignKey("cb_job_roles.cb_job_role_id"), index=True
    )
    num_questions: Mapped[int | None] = mapped_column(Integer)
    duration_minutes: Mapped[int | None] = mapped_column(Integer)
    language: Mapped[str | None] = mapped_column(String(10), default="en")
    status: Mapped[SessionStatus] = mapped_column(_enum(SessionStatus), default=SessionStatus.CREATED)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    job_role: Mapped[JobRole] = relationship(foreign_keys=[job_role_id])
    config: Mapped["InterviewConfig | None"] = relationship(
        back_populates="interview", uselist=False, cascade="all, delete-orphan"
    )

    @property
    def config_id(self):
        return self.config.id if self.config is not None else None

    @property
    def seed(self) -> int | None:
        return self.config.seed if self.config is not None else None


class InterviewConfig(CreatedAtMixin, Base):
    """What the candidate chose during setup, plus a snapshot of the resolved level and mix (cb_interview_configs)."""

    __tablename__ = "cb_interview_configs"

    id: Mapped[uuid.UUID] = mapped_column("cb_interview_config_id", Uuid, primary_key=True, default=uuid.uuid4)
    interview_id: Mapped[uuid.UUID] = mapped_column(
        "cb_interview_id", ForeignKey("cb_interviews.cb_interview_id", ondelete="CASCADE"), unique=True
    )
    package_config_id: Mapped[uuid.UUID | None] = mapped_column(
        "cb_package_config_id", ForeignKey("cb_package_configs.cb_package_config_id", ondelete="SET NULL")
    )
    experience_years: Mapped[Decimal] = mapped_column(Numeric(4, 1))
    expected_package_lpa: Mapped[Decimal] = mapped_column(Numeric(6, 2))
    target_package_lpa: Mapped[Decimal] = mapped_column(Numeric(6, 2))
    max_followups: Mapped[int] = mapped_column(Integer, default=1)
    level: Mapped[Level | None] = mapped_column(_enum(Level))
    easy_pct: Mapped[int] = mapped_column(Integer)
    medium_pct: Mapped[int] = mapped_column(Integer)
    hard_pct: Mapped[int] = mapped_column(Integer)
    # Question levels (L1..L6) resolved from the package, e.g. "3,4,5,6". None on interviews made before levels.
    levels: Mapped[str | None] = mapped_column(String(20))
    seed: Mapped[int | None] = mapped_column(Integer)

    interview: Mapped[InterviewSession] = relationship(back_populates="config")
    package_config: Mapped[PackageConfig | None] = relationship()

    # These live in cb_interviews; the old code still reads them from the config.
    @property
    def candidate_profile_id(self) -> str:
        return self.interview.candidate_profile_id

    @property
    def job_role_id(self):
        return self.interview.job_role_id

    @property
    def job_role(self) -> JobRole:
        return self.interview.job_role

    @property
    def duration_minutes(self) -> int | None:
        return self.interview.duration_minutes

    @property
    def num_questions(self) -> int | None:
        return self.interview.num_questions

    @property
    def language(self) -> str | None:
        return self.interview.language

    @property
    def level_list(self) -> list[int] | None:
        return [int(n) for n in self.levels.split(",")] if self.levels else None

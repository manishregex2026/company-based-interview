"""Interview setup: package resolve -> config snapshot -> session."""
import secrets
import uuid
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from backend.core.config import Settings
from backend.models.enums import SessionStatus
from backend.models.interview_setup import InterviewConfig, InterviewSession
from backend.models.question_bank import JobRole
from backend.schemas.interview import InterviewOut, SetupRequest
from backend.schemas.package import MixOut
from backend.services.package_service import build_preview, clamp_to_role, find_package

# No question cap: the interview ends by time, by running out of questions, or after three non-answers.
UNLIMITED_QUESTIONS = 1000

# Interview length in minutes -> number of main questions (one question for every 2 minutes).
QUESTIONS_BY_MINUTES = {5: 2, 10: 5, 15: 7, 20: 10, 25: 12, 30: 15, 35: 17, 40: 20, 45: 22}
MINUTES_PER_QUESTION = 4
MIN_QUESTIONS = 2


def questions_for_duration(minutes: int) -> int:
    """Number of main questions for an interview length. Unknown lengths use one question per 2 minutes."""
    if minutes in QUESTIONS_BY_MINUTES:
        return QUESTIONS_BY_MINUTES[minutes]
    return max(MIN_QUESTIONS, minutes // 2)


class SetupError(Exception):
    def __init__(self, message: str, status_code: int = 409):
        super().__init__(message)
        self.status_code = status_code


def to_out(session: InterviewSession, notes: list[str] | None = None) -> InterviewOut:
    cfg = session.config
    return InterviewOut(
        session_id=session.id,
        config_id=cfg.id,
        candidate_profile_id=session.candidate_profile_id,
        status=session.status,
        role_id=cfg.job_role_id,
        role=cfg.job_role.name,
        level=cfg.level,
        package=cfg.package_config.name if cfg.package_config else None,
        expected_package_lpa=float(cfg.expected_package_lpa),
        target_package_lpa=float(cfg.target_package_lpa),
        experience_years=float(cfg.experience_years),
        duration_minutes=cfg.duration_minutes,
        num_questions=cfg.num_questions,
        max_followups=cfg.max_followups,
        mix=MixOut(easy=cfg.easy_pct, medium=cfg.medium_pct, hard=cfg.hard_pct),
        created_at=session.created_at,
        started_at=session.started_at,
        notes=notes or [],
    )


def load_session(db: Session, session_id: uuid.UUID) -> InterviewSession | None:
    return db.scalar(
        select(InterviewSession)
        .options(
            joinedload(InterviewSession.job_role),
            joinedload(InterviewSession.config).joinedload(InterviewConfig.package_config),
        )
        .where(InterviewSession.id == session_id)
    )


def create_interview(db: Session, body: SetupRequest) -> InterviewOut:
    role = db.get(JobRole, body.job_role_id)
    if role is None:
        raise SetupError("Role not found", 404)
    if not role.is_active:
        raise SetupError("This role is not active")

    requested = body.num_questions or UNLIMITED_QUESTIONS
    try:
        package_range = (
            (body.package_min_lpa, body.package_max_lpa) if body.package_min_lpa is not None else None
        )
        preview = build_preview(
            db, role, body.expected_package_lpa, body.experience_years, requested, package_range=package_range
        )
    except LookupError as exc:
        raise SetupError(str(exc))
    if preview.max_questions == 0:
        raise SetupError("This role has no approved questions")

    package = find_package(db, Decimal(str(preview.target_package_lpa)))
    session = InterviewSession(
        candidate_profile_id=body.candidate_profile_id,
        company_id=role.company_id,
        job_role_id=role.id,
        duration_minutes=body.duration_minutes,
        num_questions=preview.effective_questions,
        language="en",
        status=SessionStatus.CREATED,
    )
    db.add(session)
    db.flush()

    cfg = InterviewConfig(
        interview_id=session.id,
        experience_years=Decimal(str(round(preview.resolved_experience_years, 1))),
        expected_package_lpa=Decimal(str(preview.expected_package_lpa)),
        target_package_lpa=preview.target_package_lpa,
        max_followups=getattr(Settings(), "MAX_FOLLOWUPS", 1),
        package_config_id=package.id if package else None,
        level=preview.level,
        easy_pct=preview.final_mix.easy,
        medium_pct=preview.final_mix.medium,
        hard_pct=preview.final_mix.hard,
        levels=",".join(str(n) for n in preview.levels),
        seed=secrets.randbelow(2**31 - 1) + 1,
    )
    db.add(cfg)
    db.commit()

    return to_out(load_session(db, session.id), notes=preview.notes)

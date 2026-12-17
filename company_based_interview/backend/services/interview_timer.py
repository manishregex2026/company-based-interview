"""Interview duration helpers (wall-clock based, so a reconnect does not reset the timer)."""
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from backend.models.enums import SessionStatus

GRACE_SECONDS = 60  # how long a candidate may take to start an answer after time is over


def _status_value(session) -> str:
    return getattr(session.status, "value", session.status)


def seconds_left(session) -> float | None:
    """Seconds until the interview time is over, or None if the interview is not running."""
    if _status_value(session) != "in_progress" or session.started_at is None:
        return None
    config = getattr(session, "config", None)
    minutes = getattr(config, "duration_minutes", None)
    if not minutes:
        return None
    started = session.started_at
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    elapsed = (datetime.now(timezone.utc) - started).total_seconds()
    return minutes * 60 - elapsed


def finish_interview(db: Session, session) -> bool:
    """Mark a running interview as completed. Returns False if it was not running."""
    if _status_value(session) != "in_progress":
        return False
    session.status = SessionStatus("completed")
    session.ended_at = datetime.now(timezone.utc)
    db.commit()
    return True

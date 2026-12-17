"""Unit test for the interview timer (no database, no network).

Run:  uv run python -m backend.scripts.test_timer
"""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from backend.services.interview_timer import finish_interview, seconds_left


class FakeDb:
    def __init__(self) -> None:
        self.commits = 0

    def commit(self) -> None:
        self.commits += 1


def make(status: str, started_minutes_ago: float | None, duration: int | None, naive: bool = False):
    started = None
    if started_minutes_ago is not None:
        started = datetime.now(timezone.utc) - timedelta(minutes=started_minutes_ago)
        if naive:
            started = started.replace(tzinfo=None)
    return SimpleNamespace(status=status, started_at=started, ended_at=None, config=SimpleNamespace(duration_minutes=duration))


def main() -> None:
    assert seconds_left(make("created", None, 30)) is None, "not started must return None"
    assert seconds_left(make("completed", 5, 30)) is None, "finished interview must return None"
    assert seconds_left(make("in_progress", 5, None)) is None, "missing duration must return None"

    left = seconds_left(make("in_progress", 10, 30))
    assert 1195 <= left <= 1205, f"expected about 1200 seconds, got {left}"

    assert seconds_left(make("in_progress", 40, 30)) < 0, "expired interview must be negative"
    naive_left = seconds_left(make("in_progress", 10, 30, naive=True))
    assert 1195 <= naive_left <= 1205, "naive datetime must be treated as UTC"

    db = FakeDb()
    running = make("in_progress", 40, 30)
    assert finish_interview(db, running) is True
    assert running.status.value == "completed" and running.ended_at is not None and db.commits == 1
    assert finish_interview(db, running) is False, "finishing twice must be a no-op"
    assert db.commits == 1

    print("ALL CHECKS PASSED")


if __name__ == "__main__":
    main()

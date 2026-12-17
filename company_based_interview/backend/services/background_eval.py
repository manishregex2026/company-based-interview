"""Runs the full answer evaluation in the background so the next question is not delayed."""
import logging
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor

log = logging.getLogger(__name__)
_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="eval")
_jobs: dict[str, list[Future]] = {}
_lock = threading.Lock()


def _guard(fn, *args) -> None:
    try:
        fn(*args)
    except Exception:
        log.exception("Background evaluation failed; it is repeated when the report is built")


def submit(session_id, fn, *args) -> None:
    future = _pool.submit(_guard, fn, *args)
    with _lock:
        _jobs.setdefault(str(session_id), []).append(future)


def wait(session_id, timeout: float = 60.0) -> None:
    """Wait for the background evaluations of this interview (at most `timeout` seconds in total)."""
    with _lock:
        futures = list(_jobs.get(str(session_id), []))
    end = time.monotonic() + timeout
    for future in futures:
        try:
            future.result(timeout=max(0.1, end - time.monotonic()))
        except Exception:
            pass
    with _lock:
        left = [f for f in _jobs.get(str(session_id), []) if not f.done()]
        if left:
            _jobs[str(session_id)] = left
        else:
            _jobs.pop(str(session_id), None)

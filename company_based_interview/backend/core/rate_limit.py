"""Small in-memory sliding-window rate limiter (per process; use a shared store if you run many workers)."""
import time
from collections import defaultdict, deque
from threading import Lock

from fastapi import HTTPException, Request


class RateLimiter:
    def __init__(self, max_calls: int, window_seconds: float) -> None:
        self.max_calls = max_calls
        self.window = window_seconds
        self._hits: dict[str, deque] = defaultdict(deque)
        self._lock = Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            hits = self._hits[key]
            while hits and now - hits[0] > self.window:
                hits.popleft()
            if len(hits) >= self.max_calls:
                return False
            hits.append(now)
            return True


def client_key(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def limit_per_minute(name: str, max_calls: int):
    """FastAPI dependency that answers 429 when one client calls too often."""
    limiter = RateLimiter(max_calls, 60)

    def dependency(request: Request) -> None:
        if not limiter.allow(f"{name}:{client_key(request)}"):
            raise HTTPException(status_code=429, detail="Too many requests. Please slow down.")

    return dependency

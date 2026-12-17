"""Security checks. Start the server with DEBUG=false first, then run:

    uv run python -m backend.scripts.test_security
"""
from types import SimpleNamespace

import httpx

from backend.core.config import settings
from backend.core.rate_limit import RateLimiter
from backend.routes.live_interview import _origin_allowed

BASE = "http://127.0.0.1:8000"
MISSING_ID = "00000000-0000-0000-0000-000000000000"


def fake_ws(**headers) -> SimpleNamespace:
    return SimpleNamespace(headers=headers)


def check_unit() -> None:
    limiter = RateLimiter(max_calls=3, window_seconds=60)
    assert [limiter.allow("a") for _ in range(4)] == [True, True, True, False]
    assert limiter.allow("b") is True

    assert _origin_allowed(fake_ws()) is True
    assert _origin_allowed(fake_ws(origin="http://127.0.0.1:8000", host="127.0.0.1:8000")) is True
    assert _origin_allowed(fake_ws(origin="http://evil.example", host="127.0.0.1:8000")) is False
    configured = [o.strip() for o in settings.CORS_ORIGINS.split(",") if o.strip()]
    if configured:
        assert _origin_allowed(fake_ws(origin=configured[0], host="127.0.0.1:8000")) is True
    print("PASS unit: rate limiter and websocket origin check")


def check_server() -> None:
    assert not settings.DEBUG, "Set DEBUG=false in .env and restart the server before running this test"
    with httpx.Client(base_url=BASE, timeout=60) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/docs").status_code == 404, "API docs must be disabled when DEBUG=false"
        assert client.get(f"/dev/interviews/{MISSING_ID}/log").status_code == 404, "dev routes must be hidden"
        assert client.post("/voice/speak", json={"text": "hello"}).status_code in (403, 404), "voice tools must be dev only"
        print("PASS server: docs, dev routes and voice tools are hidden")

        page = client.get("/app")
        assert page.status_code == 200
        assert "default-src 'self'" in page.headers.get("content-security-policy", "")
        assert page.headers.get("x-content-type-options") == "nosniff"
        assert "microphone=(self)" in page.headers.get("permissions-policy", "")
        print("PASS server: security headers and CSP on /app")

        too_big = (max(settings.MAX_PDF_MB, settings.MAX_AUDIO_MB) + 1) * 1024 * 1024
        response = client.post("/documents/upload", content=b"0" * too_big, headers={"Content-Type": "application/octet-stream"})
        assert response.status_code == 413, f"expected 413, got {response.status_code}"
        print("PASS server: oversized request rejected with 413")

        codes = [client.get(f"/interviews/{MISSING_ID}/current").status_code for _ in range(70)]
        assert 429 in codes, "rate limit did not trigger"
        print("PASS server: rate limit returns 429 (wait one minute before using the interview API again)")


def main() -> None:
    check_unit()
    check_server()
    print("ALL CHECKS PASSED")


if __name__ == "__main__":
    main()

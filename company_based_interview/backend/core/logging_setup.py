"""File logging. Files go to LOG_DIR (default logs/) and rotate so they never grow without limit.

logs/app.log     everything at LOG_LEVEL and above
logs/error.log   warnings and errors only
logs/access.log  one line per HTTP request (uvicorn access log)
"""
import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from backend.core.config import Settings

_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"
_MARK = "_interview_file_handler"


def _handler(path: Path, level: int) -> RotatingFileHandler:
    handler = RotatingFileHandler(path, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8")
    handler.setLevel(level)
    handler.setFormatter(logging.Formatter(_FORMAT))
    setattr(handler, _MARK, True)
    return handler


def setup_logging() -> None:
    cfg = Settings()
    log_dir = Path(cfg.LOG_DIR)
    (log_dir / "interviews").mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    if any(getattr(h, _MARK, False) for h in root.handlers):
        return  # already set up (the reloader imports the app more than once)
    level = getattr(logging, str(cfg.LOG_LEVEL).upper(), logging.INFO)
    root.setLevel(min(level, logging.INFO))
    root.addHandler(_handler(log_dir / "app.log", level))
    root.addHandler(_handler(log_dir / "error.log", logging.WARNING))
    if not any(isinstance(h, logging.StreamHandler) and h.stream is sys.stderr for h in root.handlers):
        console = logging.StreamHandler(sys.stderr)
        console.setLevel(level)
        console.setFormatter(logging.Formatter(_FORMAT))
        root.addHandler(console)
    access = logging.getLogger("uvicorn.access")
    access.setLevel(logging.INFO)
    access.addHandler(_handler(log_dir / "access.log", logging.INFO))
    logging.getLogger(__name__).info("Logging started, files are in %s", log_dir.resolve())

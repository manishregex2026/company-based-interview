"""Short neutral phrases ("Okay, got it.") that the browser plays right after a candidate's answer ends.

The clips are made with the same Sarvam voice as the interview and live in RAM only: nothing is written to disk.
They are not interview questions, so the "never store questions" rule does not apply to them.
FILLER_PHRASES=off in .env disables everything."""
import io
import logging
import os
import struct
import threading
import time
import wave
from concurrent.futures import ThreadPoolExecutor

log = logging.getLogger(__name__)

ACKNOWLEDGEMENTS = [
    "Okay, got it.",
    "Alright, thank you.",
    "I see.",
    "Understood.",
    "Okay, thanks for that.",
    "Right, thank you.",
]
THINKING = [
    "Give me just a moment.",
    "Let me think about that.",
    "One moment, please.",
]

_lock = threading.Lock()
_clips: dict[str, bytes] = {}
_state = {"phase": "idle", "failed_at": 0.0}


def enabled() -> bool:
    return os.getenv("FILLER_PHRASES", "on").strip().lower() != "off"


def _items() -> list[tuple[str, str, str]]:
    items = [(f"ack{i}", "ack", t) for i, t in enumerate(ACKNOWLEDGEMENTS)]
    items += [(f"think{i}", "think", t) for i, t in enumerate(THINKING)]
    return items


def _trim(wav: bytes) -> bytes:
    """Cuts the silence Sarvam leaves before and after a short line, so the next question is not delayed by it."""
    try:
        with wave.open(io.BytesIO(wav)) as r:
            ch, width, rate, n = r.getnchannels(), r.getsampwidth(), r.getframerate(), r.getnframes()
            raw = r.readframes(n)
        if width != 2 or ch != 1 or n < rate // 5:
            return wav
        samples = struct.unpack("<%dh" % (len(raw) // 2), raw)
        peak = max(abs(s) for s in samples) or 1
        limit = peak * 0.04
        first = next((i for i, s in enumerate(samples) if abs(s) > limit), 0)
        last = next((i for i in range(len(samples) - 1, -1, -1) if abs(samples[i]) > limit), len(samples) - 1)
        start = max(0, first - int(rate * 0.03))
        stop = min(len(samples), last + int(rate * 0.06))
        if stop - start < rate // 5:
            return wav
        out = io.BytesIO()
        with wave.open(out, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(struct.pack("<%dh" % (stop - start), *samples[start:stop]))
        return out.getvalue()
    except Exception:
        return wav


def _build() -> None:
    from backend.services.voice_service import VoiceError, _sarvam_speech  # local import: no import cycle at start-up

    def one(item):
        try:
            return item[0], _trim(_sarvam_speech(item[2]))
        except VoiceError as exc:
            log.warning("Filler phrase %s could not be made: %s", item[0], exc)
        except Exception:
            log.exception("Filler phrase %s failed", item[0])
        return item[0], None

    items = _items()
    started = time.time()
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(one, items))
    got = {k: v for k, v in results if v}
    with _lock:
        _clips.update(got)
        _state["phase"] = "ready" if got else "failed"
        _state["failed_at"] = time.time()
    chars = sum(len(t) for _, _, t in items)
    log.info("Filler phrases: %d of %d clips ready in %.1f s (%d characters of Sarvam TTS, kept in memory only)",
             len(got), len(items), time.time() - started, chars)


def ensure_started() -> None:
    if not enabled():
        return
    with _lock:
        phase = _state["phase"]
        if phase in ("building", "ready"):
            return
        if phase == "failed" and time.time() - _state["failed_at"] < 60:
            return
        _state["phase"] = "building"
    threading.Thread(target=_build, daemon=True, name="filler-build").start()


def listing() -> dict:
    ensure_started()
    with _lock:
        ready = _state["phase"] == "ready"
        phrases = [{"id": i, "kind": k} for i, k, _ in _items() if i in _clips]
    return {"enabled": enabled(), "ready": ready, "phrases": phrases}


def get_clip(clip_id: str) -> bytes | None:
    return _clips.get(clip_id)

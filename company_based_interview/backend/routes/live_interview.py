"""Live interview over WebSocket: questions are spoken (TTS), answers arrive as audio (STT).

The interview logic itself stays in interview_engine; this layer only moves messages and audio.
"""
import os
import asyncio
import json
from collections import OrderedDict
import logging
import io
import re
import time
import uuid
import wave
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from backend.core.config import Settings, settings
from backend.core.rate_limit import RateLimiter
from backend.routes.deps import get_db
from backend.routes.interview_flow import _public
from backend.schemas.flow import StepResult
from backend.services.evaluator_service import EvaluationError
from backend.services.interview_engine import (
    FlowError, complete_pending_evaluations, current_step, peek_next_question, start_interview, submit_answer,
)
from backend.services.interview_setup_service import load_session
from backend.services.interview_timer import GRACE_SECONDS, finish_interview, seconds_left
from backend.services import usage_tracker
from backend.services.voice_service import (
    VoiceError, build_stt_hint, open_speech_stream, synthesize_speech_with_source, transcribe_audio, warm_sarvam,
)

log = logging.getLogger(__name__)
router = APIRouter(tags=["live-interview"])

MAX_TEXT_CHARS = 5000
MAX_STREAM_BYTES = 20 * 1024 * 1024  # in-memory limit for one streamed answer


def _pcm_to_wav(pcm: bytes, rate: int) -> bytes:
    """Wrap raw 16-bit mono PCM in a WAV header, in memory only."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def _clean_pcm(pcm: bytes, rate: int) -> bytes:
    """Cuts the long silence before the first word and after the last word of one answer (memory only). Words are never touched:
    0.35 s stay before the first word and 0.5 s after the last. If it is not sure where speech is, the audio is returned as it is."""
    if os.getenv("STT_CLEAN", "on").strip().lower() == "off" or rate <= 0 or len(pcm) < rate * 2 * 3:
        return pcm
    from array import array
    from operator import mul

    a = array("h")
    a.frombytes(pcm[: len(pcm) // 2 * 2])
    win = max(1, rate // 50)  # 20 ms frames
    count = len(a) // win
    if count < 40:
        return pcm
    rms = []
    for i in range(count):
        seg = a[i * win:(i + 1) * win]
        rms.append((sum(map(mul, seg, seg)) / win) ** 0.5)
    floor = sorted(rms)[count // 10]  # the quiet 10 % of the frames = the background noise
    limit = max(150.0, floor * 3.0)
    voiced = [i for i, v in enumerate(rms) if v > limit]
    if len(voiced) < 10:
        return pcm
    first = max(0, voiced[0] - int(0.35 * rate / win))
    last = min(count, voiced[-1] + 1 + int(0.5 * rate / win))
    if (first + (count - last)) * win < rate * 0.6:  # nothing worth cutting
        return pcm
    cleaned = a[first * win:last * win].tobytes()
    log.info("STT audio: %.1f s -> %.1f s after cutting the silence at both ends", len(a) / rate, len(cleaned) / 2 / rate)
    return cleaned


def _attach_realtime(session, state: dict) -> None:
    """STT_WS: start sending the answer to the OpenAI Realtime WebSocket while the candidate speaks. Any failure leaves the normal upload in charge."""
    stream = state.get("stream")
    if stream is None or state.get("listen") == "ready":
        return
    try:
        from backend.services.realtime_stt import RealtimeSTT, URL, ws_enabled
        from backend.services.voice_service import _setting
        if not ws_enabled():
            return
        hint = ""
        if os.getenv("STT_HINT", "off").strip().lower() == "on":
            hint = build_stt_hint(getattr(getattr(session.config, "job_role", None), "name", ""), state.get("q_text", ""))
        pre = state.pop("rt_pre", None)  # the socket opened when the question was sent
        prewarmed = pre["fut"] if pre and pre["hint"] == hint else None
        if pre and prewarmed is None:
            asyncio.ensure_future(_discard_prewarm(pre["fut"]))
        stream["rt"] = RealtimeSTT(
            stream["pcm"], stream["rate"], _setting("OPENAI_STT_MODEL", "gpt-4o-mini-transcribe"), Settings().OPENAI_API_KEY,
            hint=hint, url=os.getenv("STT_WS_URL") or URL, prewarmed=prewarmed,
        ).start()
    except Exception as exc:
        log.warning("STT websocket could not start (%s): the normal upload is used.", exc)


async def _close_realtime(stream) -> None:
    rt = (stream or {}).get("rt")
    if rt is not None:
        try:
            await rt.close()
        except Exception:
            pass


def _prewarm_realtime(session, state: dict) -> None:
    """STT_WS: open the speech-to-text socket for the NEXT answer now (the question is being spoken), so no connect time is left in the answer."""
    if state.get("rt_pre") is not None or state.get("closing"):
        return
    try:
        from backend.services.realtime_stt import URL, ws_enabled, prewarm
        from backend.services.voice_service import _setting
        if not ws_enabled():
            return
        hint = ""
        if os.getenv("STT_HINT", "off").strip().lower() == "on":
            hint = build_stt_hint(getattr(getattr(session.config, "job_role", None), "name", ""), state.get("q_text", ""))
        state["rt_pre"] = {"hint": hint, "fut": prewarm(os.getenv("STT_WS_URL") or URL, Settings().OPENAI_API_KEY,
                                                         _setting("OPENAI_STT_MODEL", "gpt-4o-mini-transcribe"), hint)}
    except Exception as exc:
        log.warning("STT websocket could not be pre-opened (%s): it will be opened when the answer starts.", exc)


async def _discard_prewarm(fut) -> None:
    try:
        from backend.services.realtime_stt import discard
        await discard(fut)
    except Exception:
        pass


async def _drop_prewarm(state: dict) -> None:
    pre = state.pop("rt_pre", None)
    if pre:
        await _discard_prewarm(pre["fut"])


def _sniff_audio(audio: bytes) -> tuple[str, str]:
    """Guess filename and content type from the first bytes of the recording."""
    if audio[:4] == b"RIFF":
        return "answer.wav", "audio/wav"
    if audio[:4] == b"OggS":
        return "answer.ogg", "audio/ogg"
    if audio[4:8] == b"ftyp":
        return "answer.m4a", "audio/mp4"
    return "answer.webm", "audio/webm"


AUDIO_LIMITER = RateLimiter(max_calls=40, window_seconds=300)  # audio answers per interview


def _origin_allowed(ws: WebSocket) -> bool:
    """Browsers always send Origin. Accept the same host or a configured CORS origin; non-browser clients send none."""
    origin = ws.headers.get("origin")
    if not origin:
        return True
    if urlparse(origin).netloc == ws.headers.get("host", ""):
        return True
    allowed = [o.strip() for o in settings.CORS_ORIGINS.split(",") if o.strip()]
    return origin in allowed


async def _send_error(ws: WebSocket, code: str, message: str) -> None:
    await ws.send_json({"type": "error", "code": code, "message": message})


def _ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


def _wav_seconds(audio: bytes) -> float:
    try:
        with wave.open(io.BytesIO(audio), "rb") as w:
            return w.getnframes() / float(w.getframerate())
    except Exception:
        return 0.0


# Voice cache (RAM only, never on disk). Key = the exact text, value = Sarvam WAV bytes.
_TTS_CACHE: "OrderedDict[str, bytes]" = OrderedDict()
_TTS_CACHE_MAX_BYTES = 48 * 1024 * 1024
_TTS_CACHE_ONLY = {"greeting", "closing", "farewell"}  # fixed lines only; interview questions are never cached


def _tts_cache_on(purpose: str) -> bool:
    if purpose not in _TTS_CACHE_ONLY:
        return False
    return (getattr(Settings(), "TTS_CACHE", "") or "on").strip().lower() != "off"


def _tts_cache_put(text: str, audio: bytes) -> None:
    _TTS_CACHE[text] = audio
    _TTS_CACHE.move_to_end(text)
    while len(_TTS_CACHE) > 1 and sum(len(a) for a in _TTS_CACHE.values()) > _TTS_CACHE_MAX_BYTES:
        _TTS_CACHE.popitem(last=False)


def _tts_parts(text: str, purpose: str) -> list[str]:
    """The greeting is split so that only the short name part is new for every candidate."""
    if purpose == "greeting" and text.startswith("Hello ") and ". " in text:
        head, rest = text.split(". ", 1)
        return [head + ".", rest]
    return [text]


async def _timed_tts(text: str, purpose: str, **meta) -> bytes:
    """Run text-to-speech (reusing cached audio for repeated lines) and log its latency and size. VoiceError is passed on."""
    from backend.services.voice_service import _join_audio_chunks

    started = time.perf_counter()
    use_cache = _tts_cache_on(purpose)
    pieces, paid_chars, free_chars, hit_chars = [], 0, 0, 0
    try:
        for part in _tts_parts(text, purpose):
            if use_cache and part in _TTS_CACHE:
                _TTS_CACHE.move_to_end(part)
                pieces.append(_TTS_CACHE[part])
                hit_chars += len(part)
                continue
            audio, source = await run_in_threadpool(synthesize_speech_with_source, part)
            pieces.append(audio)
            if source == "sarvam":
                paid_chars += len(part)
                if use_cache:
                    _tts_cache_put(part, audio)
            else:
                free_chars += len(part)
    except VoiceError:
        usage_tracker.record("tts", purpose=purpose, chars=0, attempted_chars=len(text), latency_ms=_ms(started), failed=True, **meta)
        raise
    audio = pieces[0] if len(pieces) == 1 else _join_audio_chunks(pieces)
    provider = "sarvam" if paid_chars else ("gtts" if free_chars else "cache")
    usage_tracker.record(
        "tts", purpose=purpose, chars=paid_chars, provider=provider,
        free_chars=free_chars, cached_chars=hit_chars, latency_ms=_ms(started), audio_bytes=len(audio),
        audio_seconds=round(_wav_seconds(audio), 2), **meta,
    )
    return audio


async def _finalize(db: Session, session) -> None:
    await run_in_threadpool(complete_pending_evaluations, db, session)
    await run_in_threadpool(usage_tracker.finalize, db, session)


async def _send_question_streaming(ws: WebSocket, result: StepResult, state: dict) -> bool:
    """Speaks a question while Sarvam is still generating it. Returns False when nothing was sent (use the normal path)."""
    text = result.question.text
    started = time.perf_counter()
    stream = None
    try:
        stream = await open_speech_stream(text)
        pieces = stream.pieces()
        try:
            first = await pieces.__anext__()
        except StopAsyncIteration:
            raise VoiceError("Streaming text-to-speech returned no audio.")
    except Exception as exc:
        if stream is not None:
            await stream.aclose()
        log.warning("Streaming voice failed before the first audio, using the normal voice: %s", exc)
        return False

    lat = state.pop("lat", None)
    if lat is not None:
        answered = lat.pop("answered", None) or {}
        lat["voice_ms"] = _ms(state.get("tts_t0", started))  # ends when the first piece of sound is ready
        lat["total_ms"] = lat.get("hear_ms", 0) + lat.get("think_ms", 0) + lat["voice_ms"]
        await ws.send_json({"type": "latency", **lat})
        usage_tracker.record("latency", **{k: lat.get(k, 0) for k in ("hear_ms", "think_ms", "voice_ms", "total_ms")}, **answered)
    await ws.send_json({"type": result.kind, "has_audio": True, "audio_stream": {"rate": stream.rate}, **result.question.model_dump(mode="json")})
    total, ok = len(first), True
    try:
        await ws.send_bytes(first)
        while True:
            try:
                piece = await pieces.__anext__()
            except StopAsyncIteration:
                break
            except Exception as exc:  # Sarvam broke off in the middle: the candidate hears what arrived
                ok = False
                log.warning("Streaming voice stopped in the middle: %s", exc)
                break
            await ws.send_bytes(piece)
            total += len(piece)
    finally:
        await stream.aclose()
    try:
        await ws.send_json({"type": "audio_end", "ok": ok})
    except Exception:
        pass
    usage_tracker.record(
        "tts", purpose=result.kind, chars=len(text), provider="sarvam", free_chars=0, cached_chars=0,
        latency_ms=_ms(started), audio_bytes=total, audio_seconds=round(total / (2 * stream.rate), 2), **(state.get("q") or {}),
    )
    return True


# ---- the next DB question is certain after a last follow-up: its voice is made while the candidate answers (memory only) ----
async def _make_prepared(text: str):
    started = time.perf_counter()
    try:
        audio, source = await run_in_threadpool(synthesize_speech_with_source, text)
    except Exception as exc:
        log.warning("Could not prepare the next question voice, it will be made after the answer: %s", exc)
        return None
    return {"audio": audio, "paid": len(text) if source == "sarvam" else 0, "free": 0 if source == "sarvam" else len(text), "ms": _ms(started)}


async def _drop_prepared(state: dict) -> None:
    """Throws the prepared audio away. Its characters were paid for, so the cost is still written to the report."""
    prep = state.pop("prep", None)
    if not prep:
        return
    task = prep["task"]
    if task.done():
        done = task.result()
        chars = done["paid"] if done else 0
    else:
        chars = len(prep["text"])  # still being made: the characters will be paid for anyway
    if chars:
        usage_tracker.record(
            "tts", purpose="discarded", chars=chars, provider="sarvam", free_chars=0, cached_chars=0,
            latency_ms=0, audio_bytes=0, audio_seconds=0, **(state.get("q") or {}),
        )


async def _take_prepared(state: dict, text: str):
    """The prepared audio when it belongs exactly to this question, else None (the prepared audio stays for later)."""
    prep = state.get("prep")
    if not prep or prep["text"] != text:
        return None
    state.pop("prep", None)
    return await prep["task"]


async def _send_prepared(ws: WebSocket, result: StepResult, state: dict, prepared: dict) -> None:
    audio = prepared["audio"]
    lat = state.pop("lat", None)
    if lat is not None:
        answered = lat.pop("answered", None) or {}
        lat["voice_ms"] = _ms(state.get("tts_t0", time.perf_counter()))  # about 0: the audio was ready
        lat["total_ms"] = lat.get("hear_ms", 0) + lat.get("think_ms", 0) + lat["voice_ms"]
        await ws.send_json({"type": "latency", **lat})
        usage_tracker.record("latency", **{k: lat.get(k, 0) for k in ("hear_ms", "think_ms", "voice_ms", "total_ms")}, **answered)
    usage_tracker.record(
        "tts", purpose=result.kind, chars=prepared["paid"], provider="sarvam" if prepared["paid"] else "gtts",
        free_chars=prepared["free"], cached_chars=0, latency_ms=prepared["ms"], audio_bytes=len(audio),
        audio_seconds=round(_wav_seconds(audio), 2), prepared=True, **(state.get("q") or {}),
    )
    await ws.send_json({"type": result.kind, "has_audio": True, **result.question.model_dump(mode="json")})
    await ws.send_bytes(audio)


async def _prepare_next_question(db: Session, session, state: dict, result: StepResult) -> None:
    """Called after a question was sent. After the last allowed follow-up the next DB question is known: start its voice now."""
    want = None
    if result.kind == "followup" and not state.get("closing") and os.getenv("FAST_DB_PATH", "on").strip().lower() != "off":
        try:
            want = await run_in_threadpool(peek_next_question, db, session)
        except Exception as exc:
            log.warning("Could not look up the next question early: %s", exc)
            try:
                await run_in_threadpool(db.rollback)
            except Exception:
                pass
    prep = state.get("prep")
    if prep and prep["text"] == want:
        return  # already on its way (for example after a replay of the follow-up)
    if prep:
        await _drop_prepared(state)
    if want:
        state["prep"] = {"text": want, "task": asyncio.ensure_future(_make_prepared(want))}


async def _send_step(ws: WebSocket, db: Session, session, result: StepResult, state: dict) -> None:
    result = _public(result)
    if result.kind == "finished" or result.question is None:
        await _drop_prepared(state)  # no next question will be spoken
    if result.evaluation is not None:
        await ws.send_json({"type": "evaluation", **result.evaluation.model_dump(mode="json")})
    if (result.kind == "finished" or result.question is None) and "lat" in state:
        # last answer of the interview: there is no next question to speak, so the wait is listening + thinking only
        last = state.pop("lat")
        answered = last.pop("answered", None) or {}
        usage_tracker.record("latency", hear_ms=last.get("hear_ms", 0), think_ms=last.get("think_ms", 0), voice_ms=0,
                             total_ms=last.get("hear_ms", 0) + last.get("think_ms", 0), **answered)
    if result.kind == "finished" and result.ended_reason == "time_up":
        usage_tracker.record("end", reason="time_up")
        await _send_closing(ws, state)
        return
    if result.kind == "finished" or result.question is None:
        usage_tracker.record("end", reason=result.ended_reason or "all_questions_asked")
        await _finalize(db, session)
        await ws.send_json({"type": "finished", "status": result.status.value, "reason": result.ended_reason})
        return

    state["q"] = {"number": result.question.number, "is_followup": result.kind == "followup"}
    state["q_text"] = result.question.text
    _prewarm_realtime(session, state)
    state["tts_t0"] = time.perf_counter()
    prepared = await _take_prepared(state, result.question.text)
    if prepared is not None:  # its voice was made while the candidate was answering
        await _send_prepared(ws, result, state, prepared)
        await _prepare_next_question(db, session, state, result)
        return
    if state.get("stream_audio") and os.getenv("TTS_STREAM", "on").strip().lower() != "off":
        if await _send_question_streaming(ws, result, state):
            await _prepare_next_question(db, session, state, result)
            return
    audio = None
    try:
        audio = await _timed_tts(result.question.text, result.kind, **state["q"])
    except VoiceError as exc:
        log.warning("Text-to-speech failed: %s", exc)
        await ws.send_json({"type": "warning", "code": "tts_failed", "message": "Audio is unavailable, read the question on screen."})

    lat = state.pop("lat", None)
    if lat is not None:
        answered = lat.pop("answered", None) or {}
        lat["voice_ms"] = _ms(state.get("tts_t0", time.perf_counter()))
        lat["total_ms"] = lat.get("hear_ms", 0) + lat.get("think_ms", 0) + lat["voice_ms"]
        await ws.send_json({"type": "latency", **lat})
        usage_tracker.record("latency", **{k: lat.get(k, 0) for k in ("hear_ms", "think_ms", "voice_ms", "total_ms")}, **answered)
    await ws.send_json({"type": result.kind, "has_audio": audio is not None, **result.question.model_dump(mode="json")})
    if audio is not None:
        await ws.send_bytes(audio)
    await _prepare_next_question(db, session, state, result)


CLOSING_TEXT = (
    "That is the end of the interview. Do you have any questions?"
)
FAREWELL_WITH_QUESTION = (
    "Thank you. Good luck."
)
FAREWELL_PLAIN = "Thank you. Good luck."


def _time_is_up(session) -> bool:
    left = seconds_left(session)
    return left is not None and left <= 0


async def _send_closing(ws: WebSocket, state: dict) -> None:
    """Ask the candidate whether they have any questions. The answer comes back as a stream or closing_none."""
    state["closing"] = True
    state["listen"] = None
    state.pop("stream", None)
    await _send_spoken(ws, {"type": "closing"}, CLOSING_TEXT)


def _save_closing_note(db: Session, session, text: str) -> None:
    from backend.models.interview_runtime import ClosingNote

    ClosingNote.__table__.create(bind=db.get_bind(), checkfirst=True)
    db.add(ClosingNote(session_id=session.id, text=text[:2000]))
    db.commit()


async def _finish_closing(ws: WebSocket, db: Session, session, text: str, state: dict) -> None:
    state["closing"] = False
    text = (text or "").strip()
    if text:
        try:
            await run_in_threadpool(_save_closing_note, db, session, text)
        except Exception:
            log.exception("Could not save the closing question")
            await run_in_threadpool(db.rollback)
    await _send_spoken(ws, {"type": "farewell"}, FAREWELL_WITH_QUESTION if text else FAREWELL_PLAIN)
    await _finalize(db, session)


async def _run_engine(ws: WebSocket, db: Session, fn, *args) -> StepResult | None:
    """Run a blocking engine call in a thread and turn failures into error messages."""
    try:
        return await run_in_threadpool(fn, *args)
    except FlowError as exc:
        await _send_error(ws, "flow_error", str(exc))
    except EvaluationError:
        await _send_error(ws, "evaluation_failed", "Your answer was saved. Please send it again.")
    except Exception:
        log.exception("Unexpected error in live interview")
        await run_in_threadpool(db.rollback)
        await _send_error(ws, "internal_error", "Something went wrong. Please try again.")
    return None


_NAME_RE = re.compile(r"[^A-Za-z .'-]")
_YES_WORDS = {
    "yes", "yeah", "yep", "yup", "sure", "ready", "okay", "ok", "absolutely", "definitely",
    "begin", "start", "go", "proceed", "correct", "right",
}
_NO_WORDS = {"no", "nope", "not", "wait", "later", "hold", "dont", "don't", "never", "cant", "can't"}


def _is_ready(text: str) -> bool:
    """True when the candidate said they are ready (a clear yes and no negative word)."""
    words = set(re.findall(r"[a-z']+", (text or "").lower()))
    return bool(words & _YES_WORDS) and not (words & _NO_WORDS)


def _greeting_text(session, name: str) -> str:
    role = session.config.job_role
    hello = f"Hello {name}." if name else "Hello."
    return f"{hello} Welcome to your {role.name} interview. Are you ready to begin?"


async def _send_spoken(ws: WebSocket, payload: dict, text: str) -> None:
    """Send a JSON message with its text, followed by the spoken audio when text-to-speech works."""
    audio = None
    try:
        audio = await _timed_tts(text, str(payload.get("type", "speech")))
    except VoiceError as exc:
        log.warning("Text-to-speech failed: %s", exc)
        await ws.send_json({"type": "warning", "code": "tts_failed", "message": "Audio is unavailable, read the text on screen."})
    await ws.send_json({**payload, "text": text, "has_audio": audio is not None})
    if audio is not None:
        await ws.send_bytes(audio)


async def _handle_greet(ws: WebSocket, db: Session, session, data: dict) -> None:
    status_value = getattr(session.status, "value", session.status)
    if status_value != "created":
        await _send_error(ws, "flow_error", "The interview has already started.")
        return
    name = _NAME_RE.sub("", str(data.get("name", "")))[:40].strip()
    try:
        text = await run_in_threadpool(_greeting_text, session, name)
    except Exception:
        log.exception("Could not build the greeting")
        await run_in_threadpool(db.rollback)
        await _send_error(ws, "internal_error", "Something went wrong. Please try again.")
        return
    await _send_spoken(ws, {"type": "greeting"}, text)


async def _handle_text(ws: WebSocket, db: Session, session, raw: str, state: dict) -> None:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        await _send_error(ws, "bad_message", "Message must be valid JSON.")
        return
    kind = data.get("type") if isinstance(data, dict) else None

    if kind == "start":
        state["listen"] = None
        status_value = getattr(session.status, "value", session.status)
        fn = start_interview if status_value == "created" else current_step
        result = await _run_engine(ws, db, fn, db, session)
    elif kind == "repeat":
        result = await _run_engine(ws, db, current_step, db, session)
    elif kind == "answer_text":
        text = str(data.get("text", "")).strip()
        if len(text) > MAX_TEXT_CHARS:
            await _send_error(ws, "bad_message", f"Answer is too long (limit {MAX_TEXT_CHARS} characters).")
            return
        usage_tracker.record("answer", mode="typed", **(state.get("q") or {}))
        result = await _run_engine(ws, db, submit_answer, db, session, text, _time_is_up(session), True)
    elif kind == "skip":
        usage_tracker.record("answer", mode="skipped", **(state.get("q") or {}))
        result = await _run_engine(ws, db, submit_answer, db, session, "", _time_is_up(session))
    elif kind == "greet":
        await _handle_greet(ws, db, session, data)
        return
    elif kind == "hello":  # the browser can play streamed voice
        state["stream_audio"] = bool(data.get("stream_audio"))
        if state["stream_audio"]:
            asyncio.ensure_future(warm_sarvam())
        return
    elif kind == "listen":
        state["listen"] = "ready" if data.get("purpose") == "ready" else None
        return
    elif kind == "stream_start":
        try:
            rate = int(data.get("rate", 16000))
        except (TypeError, ValueError):
            rate = 0
        if not 8000 <= rate <= 48000:
            await _send_error(ws, "bad_message", "Unsupported audio sample rate.")
            return
        await _close_realtime(state.get("stream"))
        state["stream"] = {"pcm": bytearray(), "rate": rate, "cut": 0, "tasks": []}
        state["listen"] = "ready" if data.get("purpose") == "ready" else None
        _attach_realtime(session, state)
        return
    elif kind == "stream_cancel":
        await _close_realtime(state.pop("stream", None))
        state["listen"] = None
        _prewarm_realtime(session, state)
        return
    elif kind == "stream_end":
        stream = state.pop("stream", None)
        if not stream or len(stream["pcm"]) < 3200:
            await _close_realtime(stream)
            state["listen"] = None
            _prewarm_realtime(session, state)
            await _send_error(ws, "no_speech", "No speech detected. Please answer again, or skip this question.")
            return
        if state.get("stream_audio"):
            asyncio.ensure_future(warm_sarvam())  # the next question reuses a fresh connection
        rate = stream["rate"]
        state["stt_t0"] = (time.time(), time.perf_counter())  # the listen time starts when the answer is submitted
        rt = stream.get("rt")
        rt_task = asyncio.ensure_future(rt.finish()) if rt is not None else None  # sends the rest, commits, waits for the text
        wav = _pcm_to_wav(await run_in_threadpool(_clean_pcm, bytes(stream["pcm"]), rate), rate)
        tail = await run_in_threadpool(_clean_pcm, bytes(stream["pcm"][stream.get("cut", 0):]), rate) if stream.get("tasks") else b""
        state["pre"] = {"tasks": stream.get("tasks") or [], "tail": tail, "rate": rate}
        if rt_task is not None:
            rt_text = await rt_task
            if rt_text is not None:
                from backend.services.voice_service import _clean_transcript
                state["rt_text"] = _clean_transcript(rt_text, getattr(rt, "_hint", ""))
                log.info("STT: the answer was transcribed over the WebSocket")
            else:
                log.info("STT: the WebSocket gave no text, using the normal upload for this answer")
        await _handle_audio(ws, db, session, wav, state)
        return
    elif kind == "felt":  # FILLER_PHRASES: what the candidate heard after an answer ended
        try:
            usage_tracker.record(
                "felt", first_sound_ms=max(0, min(int(data.get("first_sound_ms", 0)), 120000)),
                longest_quiet_ms=max(0, min(int(data.get("longest_quiet_ms", 0)), 120000)),
                filler=str(data.get("filler", ""))[:12])
        except (TypeError, ValueError):
            pass
        return
    elif kind == "closing_none":
        if state.get("closing"):
            await _finish_closing(ws, db, session, "", state)
        return
    elif kind == "end":
        await _drop_prepared(state)
        ended = await run_in_threadpool(finish_interview, db, session)
        if not ended:
            await _send_error(ws, "flow_error", "The interview is not running.")
            return
        usage_tracker.record("end", reason="ended_by_candidate")
        await _finalize(db, session)
        await ws.send_json({"type": "finished", "status": "completed"})
        return
    else:
        await _send_error(ws, "unknown_type", f"Unknown message type: {kind!r}")
        return

    if result is not None:
        await _send_step(ws, db, session, result, state)


try:
    PRE_SECONDS = max(6, min(40, int(os.getenv("STT_PRE_SECONDS", "8"))))  # length of a background part, seconds
except ValueError:
    PRE_SECONDS = 20


def _quiet_cut(pcm, start: int, rate: int, force: bool = False):
    """Byte offset in the middle of the quietest 100 ms window inside the last 3 s of pcm.
    Returns None when that window is not clearly quieter than the rest (unless force is True)."""
    from array import array
    win = (rate // 10) * 2
    lo = max(start, len(pcm) - rate * 2 * 3)
    lo -= lo % 2
    best, best_at, pos = None, len(pcm) - win, lo
    while pos + win <= len(pcm):
        a = array("h")
        a.frombytes(bytes(pcm[pos:pos + win]))
        energy = sum(x * x for x in a) / max(len(a), 1)
        if best is None or energy < best:
            best, best_at = energy, pos
        pos += win
    if not force:
        seg = array("h")
        seg.frombytes(bytes(pcm[start:len(pcm) - (len(pcm) - start) % 2]))
        step = max(len(seg) // 4000, 1)
        mean = sum(x * x for x in seg[::step]) / max(len(seg[::step]), 1)
        if best is None or best > 0.1 * mean:
            return None
    at = best_at + win // 2
    return at - (at % 2)


def _loud_enough(pcm: bytes, rate: int) -> bool:
    """True if any 100 ms window of pcm looks like speech (not only silence)."""
    from array import array
    win = (rate // 10) * 2
    for pos in range(0, max(len(pcm) - win, 0) + 1, win):
        a = array("h")
        a.frombytes(pcm[pos:pos + win])
        if a and (sum(x * x for x in a) / len(a)) ** 0.5 >= 250:
            return True
    return False


async def _stt_part(pcm: bytes, rate: int, hint: str):
    """Transcribe one finished part of an answer. Returns None if it failed."""
    try:
        return await run_in_threadpool(transcribe_audio, _pcm_to_wav(pcm, rate), "answer.wav", "audio/wav", hint)
    except Exception as exc:
        log.warning("Part transcription failed, the whole answer will be transcribed at the end: %s", exc)
        return None


def _maybe_pretranscribe(session, state: dict, stream: dict) -> None:
    """Start transcribing the finished part of a long answer while the candidate is still speaking."""
    if os.getenv("STT_PRE", "off").strip().lower() == "off":
        return
    if state.get("closing") or state.get("listen") == "ready":
        return
    rate, pcm = stream["rate"], stream["pcm"]
    if len(pcm) - stream["cut"] < rate * 2 * (PRE_SECONDS + 3):
        return
    at = _quiet_cut(pcm, stream["cut"], rate, force=len(pcm) - stream["cut"] >= rate * 2 * (PRE_SECONDS + 12))
    if at is None or at <= stream["cut"]:
        return
    part = bytes(pcm[stream["cut"]:at])
    stream["cut"] = at
    hint = ""
    if os.getenv("STT_HINT", "off").strip().lower() == "on":
        hint = build_stt_hint(getattr(getattr(session.config, "job_role", None), "name", ""), state.get("q_text", ""))
    stream["tasks"].append(asyncio.ensure_future(_stt_part(part, rate, hint)))


async def _transcribe_with_parts(audio: bytes, filename: str, content_type: str, hint: str, pre) -> str:
    """Join the background parts with the last part. Falls back to one call for the whole answer."""
    if not pre or not pre.get("tasks"):
        return await run_in_threadpool(transcribe_audio, audio, filename, content_type, hint)
    parts = await asyncio.gather(*pre["tasks"])
    if any(p is None for p in parts):
        return await run_in_threadpool(transcribe_audio, audio, filename, content_type, hint)
    tail = ""
    if _loud_enough(pre["tail"], pre["rate"]):
        tail = await run_in_threadpool(transcribe_audio, _pcm_to_wav(pre["tail"], pre["rate"]), "answer.wav", "audio/wav", hint)
    return " ".join(p.strip() for p in [*parts, tail] if p and p.strip()).strip()


async def _handle_audio(ws: WebSocket, db: Session, session, audio: bytes, state: dict) -> None:
    if not AUDIO_LIMITER.allow(str(session.id)):
        await _send_error(ws, "rate_limited", "Too many audio answers. Please wait a moment.")
        return
    filename, content_type = _sniff_audio(audio)
    purpose = "closing" if state.get("closing") else ("ready" if state.get("listen") == "ready" else "answer")
    meta = dict(state.get("q") or {}) if purpose == "answer" else {}
    received_at, started = state.pop("stt_t0", None) or (time.time(), time.perf_counter())
    try:
        hint = build_stt_hint(getattr(getattr(session.config, "job_role", None), "name", ""), state.get("q_text", "")) if (purpose == "answer" and os.getenv("STT_HINT", "off").strip().lower() == "on") else ""
        rt_text = state.pop("rt_text", None)
        if rt_text is not None:  # already transcribed over the WebSocket
            state.pop("pre", None)
            text = rt_text
        else:
            text = await _transcribe_with_parts(audio, filename, content_type, hint, state.pop("pre", None))
    except VoiceError as exc:
        usage_tracker.record("stt", purpose=purpose, audio_seconds=0, latency_ms=_ms(started), received_at=received_at, failed=True, **meta)
        if not state.get("closing"):
            await _send_error(ws, "stt_failed", str(exc))
            return
        text = ""
    else:
        usage_tracker.record(
            "stt", purpose=purpose, audio_seconds=round(_wav_seconds(audio), 2), latency_ms=_ms(started),
            received_at=received_at, text_chars=len(text), **meta,
        )

    if state.get("closing"):
        await _finish_closing(ws, db, session, text, state)
        return

    if state.get("listen") == "ready":
        state["listen"] = None
        await ws.send_json({"type": "ready_result", "text": text, "ready": _is_ready(text)})
        return

    state["lat"] = {"hear_ms": _ms(started), "answered": dict(state.get("q") or {})}
    await ws.send_json({"type": "transcript", "text": text})
    if not text:
        await _send_error(ws, "no_speech", "No speech detected. Please answer again, or skip this question.")
        return

    think_started = time.perf_counter()
    result = await _run_engine(ws, db, submit_answer, db, session, text, _time_is_up(session), True, _wav_seconds(audio))
    if "lat" in state:
        state["lat"]["think_ms"] = _ms(think_started)
    if result is not None:
        await _send_step(ws, db, session, result, state)


async def _begin_closing(ws: WebSocket, db: Session, session, state: dict) -> None:
    """Time is over and no answer is coming: complete the interview and ask for closing questions."""
    await run_in_threadpool(finish_interview, db, session)
    usage_tracker.record("end", reason="time_up_no_answer")
    await ws.send_json({"type": "time_up"})
    await _send_closing(ws, state)


API_PING_SECONDS = int(os.getenv("API_PING_S", "12") or 0)


async def _keepalive() -> None:
    """Keeps the HTTPS connections to the speech-to-text / LLM provider open while the interview is running."""
    from backend.services.llm_service import default_provider, warm_connections
    from backend.services.voice_service import _setting
    names = {default_provider(), _setting("STT_PROVIDER", "openai").strip().lower()}
    count = 0
    while True:
        warmed = await run_in_threadpool(warm_connections, names)
        count += 1
        if count <= 2 and warmed:
            log.info("OpenAI connections (%s): %s ms (%s)", ", ".join(sorted(warmed)), max(warmed.values()),
                     "first call, includes the TLS handshake" if count == 1 else "connection reused")
        await asyncio.sleep(API_PING_SECONDS)


@router.websocket("/ws/interviews/{session_id}")
async def live_interview(ws: WebSocket, session_id: uuid.UUID, db: Session = Depends(get_db)):
    if not _origin_allowed(ws):
        await ws.close(code=4403, reason="Origin not allowed")
        return
    session = await run_in_threadpool(load_session, db, session_id)
    if session is None:
        await ws.close(code=4404, reason="Interview not found")
        return
    await ws.accept()
    usage_tracker.bind(str(session.id))
    state: dict = {"listen": None}
    keep = asyncio.ensure_future(_keepalive()) if API_PING_SECONDS > 0 else None
    try:
        while True:
            remaining = await run_in_threadpool(seconds_left, session)
            if remaining is not None and remaining + GRACE_SECONDS <= 0 and state.get("stream") is None:
                await _begin_closing(ws, db, session, state)
                continue
            try:
                if remaining is None:
                    message = await ws.receive()
                else:
                    message = await asyncio.wait_for(ws.receive(), timeout=max(remaining, 0) + GRACE_SECONDS)
            except asyncio.TimeoutError:
                await _begin_closing(ws, db, session, state)
                continue
            if message["type"] == "websocket.disconnect":
                break
            if message.get("bytes") is not None:
                stream = state.get("stream")
                if stream is not None:
                    if len(stream["pcm"]) + len(message["bytes"]) <= MAX_STREAM_BYTES:
                        stream["pcm"].extend(message["bytes"])
                        _maybe_pretranscribe(session, state, stream)
                else:
                    await _handle_audio(ws, db, session, message["bytes"], state)
            elif message.get("text") is not None:
                await _handle_text(ws, db, session, message["text"], state)
            left = await run_in_threadpool(seconds_left, session)
            if left is not None:
                await ws.send_json({"type": "time", "seconds_left": max(int(left), 0)})
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        log.exception("Live interview crashed")
        try:
            detail = f"{type(exc).__name__}: {exc}" if Settings().DEBUG else "Internal error."
            await _send_error(ws, "internal_error", detail)
            await ws.close(code=1011)
        except Exception:
            pass
    finally:
        if keep is not None:
            keep.cancel()
        await _close_realtime(state.get("stream"))
        await _drop_prewarm(state)
        try:
            if getattr(session.status, "value", session.status) == "completed" and not usage_tracker.report_exists(str(session.id)):
                await _finalize(db, session)
        except Exception:
            log.exception("Could not write the interview usage report")

"""Speech-to-text over the OpenAI Realtime WebSocket (transcription session, manual commit).

The audio goes to OpenAI WHILE the candidate is speaking (24 kHz PCM, small chunks). When the candidate presses Done, only the last fraction of a second
is sent, the buffer is committed and the final text comes back: no big upload and no new connection after the answer. It is still ONE transcription
of the whole answer (no partial texts are used), with the same model as before (OPENAI_STT_MODEL, gpt-4o-mini-transcribe). Nothing is stored on disk.

The silence before the first word and after the last word is not sent (the same rule as the normal path: 0.35 s before, 0.5 s after).
Any problem (no connection, an error event, no answer in time) returns None: the caller then uses the normal Opus / FLAC upload for the same audio.
"""
import asyncio
import base64
import json
import logging
import math
import os
import ssl
import time

import numpy as np

log = logging.getLogger(__name__)

URL = "wss://api.openai.com/v1/realtime?intent=transcription"
OUT_RATE = 24000          # the Realtime API takes 24 kHz, 16-bit, mono PCM
HOLD_SECONDS = 0.6        # the newest audio is held back: the end of the speech is not known until the candidate presses Done
TICK_SECONDS = 0.2
CONNECT_TIMEOUT = 5.0
HEDGE_AFTER = 2.5         # a connect that takes longer gets a second attempt in parallel
OPEN_DEADLINE = 8.0       # the whole opening (both attempts) must be done by then
READY_WAIT_AT_DONE = 2.0  # at Done, wait at most this long for a connection that is still opening
FINISH_TIMEOUT = float(os.getenv("STT_WS_TIMEOUT", "6") or 6)  # seconds to wait for the text after the commit
MIN_COMMIT_BYTES = 4800   # 100 ms at 24 kHz: the API rejects a shorter buffer


def ws_enabled() -> bool:
    """STT_WS=off (environment or .env) turns this off. Needs the OpenAI key and OpenAI as the STT provider."""
    from backend.core.config import Settings
    from backend.services.voice_service import _env_switch, _setting
    if _env_switch("STT_WS", "on").strip().lower() == "off":
        return False
    return bool(Settings().OPENAI_API_KEY) and _setting("STT_PROVIDER", "openai").strip().lower() == "openai"


def speech_span(pcm, rate: int, partial: bool = False):
    """(first_byte, last_byte) of the speech in 16-bit mono PCM, with 0.35 s before the first and 0.5 s after the last voiced frame
    (the same rule as _clean_pcm in the live route). None when it is not sure. In partial mode only the start is meaningful."""
    if rate <= 0:
        return None
    a = np.frombuffer(bytes(pcm[: len(pcm) // 2 * 2]), dtype="<i2").astype(np.float64)
    win = max(1, rate // 50)  # 20 ms frames
    count = len(a) // win
    if count < 40:
        return None
    rms = np.sqrt((a[: count * win].reshape(count, win) ** 2).mean(axis=1))
    floor = float(np.sort(rms)[count // 10])  # the quiet 10 % of the frames = the background noise
    voiced = np.nonzero(rms > max(150.0, floor * 3.0))[0]
    if len(voiced) < 10:
        return None
    first = max(0, int(voiced[0]) - int(0.35 * rate / win))
    last = min(count, int(voiced[-1]) + 1 + int(0.5 * rate / win))
    if not partial and (first + (count - last)) * win < rate * 0.6:  # nothing worth cutting
        return 0, len(a) * 2
    return first * win * 2, last * win * 2


def resample_chunk(raw: bytes, rate: int, lo: int, n0: int, n_end: int) -> bytes:
    """Output samples n0 .. n_end-1 of the 24 kHz version of 16-bit mono PCM. `raw` starts at source sample `lo`; positions are global, so
    consecutive chunks join without a gap or a click (linear interpolation). `raw` must hold every source sample these outputs need."""
    if n_end <= n0:
        return b""
    a = np.frombuffer(raw, dtype="<i2")
    if rate == OUT_RATE:
        return a[n0 - lo:n_end - lo].tobytes()
    pos = np.arange(n0, n_end, dtype=np.float64) * rate / OUT_RATE - lo
    i0 = np.floor(pos).astype(np.int64)
    frac = pos - i0
    i1 = np.minimum(i0 + 1, len(a) - 1)
    out = a[i0] * (1.0 - frac) + a[i1] * frac
    return np.clip(np.rint(out), -32768, 32767).astype("<i2").tobytes()


async def _open(url: str, headers: dict):
    from backend.services.voice_service import _SSL_CONTEXT
    try:
        from websockets.asyncio.client import connect  # websockets 13 and newer
        return await connect(url, additional_headers=headers, ssl=_SSL_CONTEXT if url.startswith("wss") else None,
                             open_timeout=CONNECT_TIMEOUT, max_size=None, ping_interval=20, ping_timeout=20)
    except ImportError:
        import websockets  # older versions
        return await websockets.connect(url, extra_headers=headers, ssl=_SSL_CONTEXT if url.startswith("wss") else None,
                                        open_timeout=CONNECT_TIMEOUT, max_size=None, ping_interval=20, ping_timeout=20)


async def _quiet_close(ws) -> None:
    try:
        await asyncio.wait_for(ws.close(), 1.0)
    except Exception:
        pass


def _is_open(ws) -> bool:
    try:
        state = getattr(ws, "state", None)
        if state is not None:
            return getattr(state, "name", str(state)) == "OPEN"
        return not getattr(ws, "closed", False)
    except Exception:
        return False


async def _open_hedged(url: str, headers: dict):
    """Open the socket. When the first attempt is slow (HEDGE_AFTER s) a second one starts in parallel and the first one that connects wins.
    Whatever happens (also a cancel from outside), no attempt is left running and no extra connected socket is left open."""
    tasks = [asyncio.ensure_future(_open(url, headers))]
    winner = None
    try:
        done, _ = await asyncio.wait(tasks, timeout=HEDGE_AFTER)
        if not done:
            log.info("STT websocket: the connect is slow, a second attempt starts in parallel")
            tasks.append(asyncio.ensure_future(_open(url, headers)))
        error = None
        while True:
            for task in tasks:
                if winner is None and task.done() and not task.cancelled():
                    if task.exception() is None:
                        winner = task.result()
                    else:
                        error = task.exception()
            if winner is not None:
                return winner
            live = [t for t in tasks if not t.done()]
            if not live:
                raise error or RuntimeError("connect failed")
            await asyncio.wait(live, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
            elif not task.cancelled() and task.exception() is None and task.result() is not winner:
                asyncio.ensure_future(_quiet_close(task.result()))


async def open_session(url: str, key: str, model: str, hint: str):
    """A connected socket with the transcription session already configured."""
    ws = await asyncio.wait_for(_open_hedged(url, {"Authorization": f"Bearer {key}"}), OPEN_DEADLINE)
    transcription = {"model": model, "language": "en"}
    if hint:
        transcription["prompt"] = hint
    try:
        await ws.send(json.dumps({"type": "session.update", "session": {"type": "transcription", "audio": {"input": {
            "format": {"type": "audio/pcm", "rate": OUT_RATE}, "transcription": transcription, "turn_detection": None}}}}))
    except Exception:
        await _quiet_close(ws)
        raise
    return ws


def prewarm(url: str, key: str, model: str, hint: str) -> "asyncio.Future":
    """Start opening a socket for the NEXT answer (called when the question is sent). The result is handed to RealtimeSTT(prewarmed=...)."""
    fut = asyncio.ensure_future(open_session(url, key, model, hint))
    fut.add_done_callback(lambda f: None if f.cancelled() else f.exception())  # mark the error as retrieved
    return fut


async def discard(fut) -> None:
    """Throw a pre-opened socket away (not needed any more)."""
    if fut is None:
        return
    if not fut.done():
        fut.cancel()
        return
    if not fut.cancelled() and fut.exception() is None:
        await _quiet_close(fut.result())


class RealtimeSTT:
    """One answer. `raw` is the bytearray the live route fills with 16-bit mono PCM; it is only read here."""

    def __init__(self, raw: bytearray, rate: int, model: str, api_key: str, hint: str = "", url: str = URL, prewarmed=None):
        self._raw, self._rate, self._model, self._key, self._hint, self._url = raw, rate, model, api_key, hint, url
        self._ws = None
        self._ready = asyncio.Event()
        self._failed: str | None = None
        self._result: asyncio.Future = asyncio.get_running_loop().create_future()
        self._start: int | None = None   # first source byte that is sent
        self._n = 0                      # next output sample index (24 kHz grid)
        self._sent_samples = 0
        self._sent_before_done = 0
        self._lock = asyncio.Lock()
        self._finishing = False
        self._tasks: list[asyncio.Future] = []
        self._opened_at = time.perf_counter()
        self._pre = prewarmed            # a socket opened when the question was sent (a Future), or None
        self._commit_sent: float | None = None
        self._commit_ack: float | None = None

    def start(self) -> "RealtimeSTT":
        self._tasks.append(asyncio.ensure_future(self._connect()))
        self._tasks.append(asyncio.ensure_future(self._sender()))
        return self

    # ---- connection ----
    async def _connect(self) -> None:
        try:
            ws = None
            if self._pre is not None:  # opened when the question was sent: normally ready long before the answer starts
                try:
                    ws = await asyncio.wait_for(asyncio.shield(self._pre), OPEN_DEADLINE)
                    if not _is_open(ws):
                        ws = None
                except Exception:
                    ws = None
                if ws is not None:
                    log.info("STT websocket: the pre-opened socket is used (waited %.0f ms)", (time.perf_counter() - self._opened_at) * 1000)
                else:
                    log.info("STT websocket: the pre-opened socket was not usable, opening a new one")
            if ws is None:
                ws = await open_session(self._url, self._key, self._model, self._hint)
                log.info("STT websocket: connected in %.0f ms", (time.perf_counter() - self._opened_at) * 1000)
            self._ws = ws
            self._tasks.append(asyncio.ensure_future(self._reader()))
        except Exception as exc:
            self._fail(f"connection failed: {exc}")
        finally:
            self._ready.set()

    def _fail(self, why: str) -> None:
        if self._failed is None:
            self._failed = why
            log.warning("STT websocket: %s (the normal upload will be used for this answer)", why)
        if not self._result.done():
            self._result.set_exception(RuntimeError(why))
            self._result.exception()  # mark as retrieved: no "never retrieved" warning when nobody waits

    async def _reader(self) -> None:
        try:
            async for message in self._ws:
                event = json.loads(message)
                kind = event.get("type")
                if kind == "input_audio_buffer.committed":
                    self._commit_ack = time.perf_counter()
                elif kind == "conversation.item.input_audio_transcription.completed":
                    if not self._result.done():
                        self._result.set_result(str(event.get("transcript") or ""))
                elif kind == "conversation.item.input_audio_transcription.failed":
                    self._fail(f"transcription failed: {(event.get('error') or {}).get('message', event)}")
                elif kind == "error":
                    self._fail(f"error event: {(event.get('error') or {}).get('message', event)}")
        except Exception as exc:
            if not self._result.done():
                self._fail(f"connection lost: {exc}")

    # ---- sending ----
    async def _sender(self) -> None:
        await self._ready.wait()
        while self._failed is None and not self._finishing:
            await asyncio.sleep(TICK_SECONDS)
            if self._finishing or self._failed is not None:
                break
            try:
                await self._pump()
            except Exception as exc:
                self._fail(f"sending failed: {exc}")

    async def _pump(self) -> None:
        raw_len = len(self._raw)
        if self._start is None:
            if raw_len < self._rate * 2 * 0.8:
                return
            span = await asyncio.get_running_loop().run_in_executor(
                None, speech_span, bytes(self._raw[: self._rate * 2 * 12]), self._rate, True)
            if span is None:
                return  # no speech yet: nothing is sent
            self._start = span[0]
            self._n = math.ceil(self._start // 2 * OUT_RATE / self._rate)
        await self._send_upto(raw_len - int(HOLD_SECONDS * self._rate) * 2)

    async def _send_upto(self, end_byte: int) -> None:
        async with self._lock:
            samples = end_byte // 2
            if samples < 2 or self._ws is None:
                return
            n_end = int((samples - 1) * OUT_RATE / self._rate) + 1
            if n_end <= self._n:
                return
            lo = int(self._n * self._rate / OUT_RATE)  # first source sample needed
            raw = bytes(self._raw[lo * 2: samples * 2])
            pcm = resample_chunk(raw, self._rate, lo, self._n, n_end)
            self._n = n_end
            self._sent_samples += len(pcm) // 2
            if not self._finishing:
                self._sent_before_done += len(pcm)
            if pcm:
                await self._ws.send(json.dumps({"type": "input_audio_buffer.append", "audio": base64.b64encode(pcm).decode("ascii")}))

    # ---- the end of the answer ----
    async def finish(self) -> str | None:
        """Send the rest, commit, and return the text (an empty string for silence). None means: use the normal upload."""
        done_at = time.perf_counter()
        self._finishing = True
        try:
            try:
                await asyncio.wait_for(self._ready.wait(), READY_WAIT_AT_DONE)
            except asyncio.TimeoutError:
                self._fail("no connection yet when the answer ended")
            if self._failed is not None:
                return None
            loop = asyncio.get_running_loop()
            raw_all = bytes(self._raw)
            span = await loop.run_in_executor(None, speech_span, raw_all, self._rate, False)
            first, last = span if span else (0, len(raw_all) // 2 * 2)
            if self._start is None:
                self._start = first
                self._n = math.ceil(first // 2 * OUT_RATE / self._rate)
            await self._send_upto(max(last, 2))
            if self._failed is not None:
                return None
            if self._sent_samples * 2 < MIN_COMMIT_BYTES:
                self._fail("too little audio to commit")
                return None
            self._commit_sent = time.perf_counter()
            await self._ws.send(json.dumps({"type": "input_audio_buffer.commit"}))
            text = await asyncio.wait_for(self._result, FINISH_TIMEOUT)
            now = time.perf_counter()
            sent = self._commit_sent or now
            ack = f"{(self._commit_ack - sent) * 1000:.0f}" if self._commit_ack else "n/a"
            log.info("STT websocket: %.1f s of audio, %d KB sent while speaking, %d KB after Done, text %.0f ms after Done (%d words) "
                     "[Done to commit %.0f ms, commit ack %s ms, transcript %.0f ms after the commit]",
                     self._sent_samples / OUT_RATE, self._sent_before_done // 1024,
                     max(0, self._sent_samples * 2 - self._sent_before_done) // 1024, (now - done_at) * 1000, len(text.split()),
                     (sent - done_at) * 1000, ack, (now - sent) * 1000)
            return text
        except asyncio.TimeoutError:
            self._fail(f"no text within {FINISH_TIMEOUT:g} s after the commit")
            return None
        except Exception as exc:
            self._fail(f"finish failed: {exc}")
            return None
        finally:
            asyncio.ensure_future(self.close())  # the close handshake takes ~1 s here: the answer must not wait for it

    async def close(self) -> None:
        for task in self._tasks:
            if task is not asyncio.current_task():
                task.cancel()
        ws, self._ws = self._ws, None
        if ws is not None:
            try:
                await asyncio.wait_for(ws.close(), 1.0)
            except Exception:
                pass

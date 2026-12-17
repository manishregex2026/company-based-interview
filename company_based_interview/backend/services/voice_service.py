import base64
import io
import wave
import logging
import os
import ssl
import time

import httpx
from openai import Timeout
import truststore

from backend.core.config import Settings
from backend.services.llm_service import _client

SARVAM_TTS_URL = "https://api.sarvam.ai/text-to-speech"
# Use the operating system certificate store so missing intermediate certificates are resolved.
_SSL_CONTEXT = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
MAX_AUDIO_BYTES = Settings().MAX_AUDIO_MB * 1024 * 1024  # limit comes from .env (MAX_AUDIO_MB)
MAX_TTS_CHARS = 2500
TTS_ATTEMPTS = 3  # tries per question audio (network errors, 429 and 5xx are retried)
ALLOWED_AUDIO_TYPES = {
    "audio/webm", "audio/ogg", "audio/wav", "audio/x-wav", "audio/mpeg",
    "audio/mp3", "audio/mp4", "audio/m4a", "audio/x-m4a", "video/webm",
}


log = logging.getLogger(__name__)


class VoiceError(RuntimeError):
    """Raised when speech-to-text or text-to-speech fails."""


def _setting(name: str, default: str = "") -> str:
    value = getattr(Settings(), name, "") or os.environ.get(name, "")
    return value or default


def _speaker_for(model: str) -> str:
    """The speaker from .env, or a valid default for the model (speakers are not shared between models)."""
    chosen = _setting("SARVAM_TTS_SPEAKER")
    if chosen:
        return chosen
    return "simran_en_customer" if "v4" in model else "shubh"


_STOP = {
    "would", "could", "should", "about", "which", "their", "there", "these", "those", "where", "while", "using", "explain",
    "describe", "difficult", "between", "because", "whether", "design", "approach", "example", "candidate", "request", "system",
}
_END_JUNK = ("thank you for watching", "thanks for watching", "thank you very much", "thank you", "thanks", "bye")


def build_stt_hint(role: str, question: str, limit: int = 14) -> str:
    """A short word list for Whisper: the role and the technical words of the question (never the whole sentence)."""
    import re

    words, seen = [], set()
    for w in re.findall(r"[A-Za-z][A-Za-z0-9+#./-]{3,}", question or ""):
        key = w.lower()
        if key in seen or key in _STOP:
            continue
        seen.add(key)
        words.append(w.rstrip(".,/-"))
        if len(words) >= limit:
            break
    parts = [f"Technical job interview for {role}." if role else "Technical job interview."]
    if words:
        parts.append("Terms: " + ", ".join(words) + ".")
    return " ".join(parts)[:400]


def _clean_transcript(text: str, hint: str = "") -> str:
    """Removes typical Whisper inventions: the hint echoed back, a looped sentence and a made-up closing 'Thank you.'"""
    import re

    text = (text or "").strip()
    if not text:
        return ""
    if hint and (text in hint or text.startswith("Technical job interview") or text.startswith("Terms:")):
        return ""
    parts = re.split(r"(?<=[.!?])\s+", text)
    out, i = [], 0
    while i < len(parts):
        j = i
        while j + 1 < len(parts) and parts[j + 1].strip().lower() == parts[i].strip().lower():
            j += 1
        count = j - i + 1
        out.extend([parts[i]] if count >= 4 else parts[i:j + 1])  # the same sentence 4+ times in a row is a loop, keep one copy
        i = j + 1
    text = " ".join(out).strip()
    words = text.split()
    low = text.lower().rstrip(" .!?")
    if len(words) > 12:
        for junk in _END_JUNK:
            if low.endswith(" " + junk):
                text = text[: len(text.rstrip(" .!?")) - len(junk)].rstrip(" ,.") + "."
                break
    return text


_FLAC_WARNED = False


def _wav_to_flac(wav: bytes) -> bytes | None:
    """STT_FLAC: lossless FLAC of a 16-bit mono WAV (about half the bytes to upload). Returns None when anything is unsure."""
    global _FLAC_WARNED
    if os.getenv("STT_FLAC", "on").strip().lower() == "off":
        return None
    try:
        import soundfile as sf
    except Exception:
        if not _FLAC_WARNED:
            _FLAC_WARNED = True
            log.info("STT: run  uv add soundfile  to upload FLAC instead of WAV (about half the bytes, same sound).")
        return None
    try:
        data, rate = sf.read(io.BytesIO(wav), dtype="int16")
        if data.ndim != 1 or len(data) < 1600:
            return None
        out = io.BytesIO()
        sf.write(out, data, rate, format="FLAC", subtype="PCM_16")
        flac = out.getvalue()
        back, _ = sf.read(io.BytesIO(flac), dtype="int16")
        if len(back) != len(data) or not (back == data).all():
            log.warning("STT: FLAC check failed, sending WAV instead.")
            return None
        if len(flac) >= len(wav):
            return None
        log.info("STT upload: WAV %d KB -> FLAC %d KB (lossless, verified)", len(wav) // 1024, len(flac) // 1024)
        return flac
    except Exception as exc:
        log.warning("STT: FLAC failed (%s), sending WAV instead.", exc)
        return None


_ENV_FILE_CACHE: dict | None = None


def _env_switch(name: str, default: str) -> str:
    """A switch from the real environment, else from the .env file (the Settings class does not export unknown keys to os.environ)."""
    global _ENV_FILE_CACHE
    value = os.environ.get(name)
    if value:
        return value
    if _ENV_FILE_CACHE is None:
        _ENV_FILE_CACHE = {}
        try:
            for line in open(".env", encoding="utf-8").read().splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    _ENV_FILE_CACHE[k.strip()] = v.split(" #")[0].strip().strip('"').strip("'")
        except OSError:
            pass
    return _ENV_FILE_CACHE.get(name) or default


_OPUS_WARNED = False
_OPUS_RATES = (8000, 12000, 16000, 24000, 48000)


def _wav_to_opus(wav: bytes) -> bytes | None:
    """STT_CODEC=opus: Ogg/Opus of a 16-bit mono WAV (about 7x fewer bytes than FLAC). Returns None when anything is unsure (FLAC is used then)."""
    global _OPUS_WARNED
    if _env_switch("STT_CODEC", "flac").strip().lower() != "opus":
        return None
    try:
        import numpy as np
        import soundfile as sf
        import av
    except Exception:
        if not _OPUS_WARNED:
            _OPUS_WARNED = True
            log.info("STT_CODEC=opus needs  uv add av  (and soundfile); sending FLAC instead.")
        return None
    try:
        data, rate = sf.read(io.BytesIO(wav), dtype="int16")
        if data.ndim != 1 or len(data) < 1600 or rate not in _OPUS_RATES:
            return None
        kbps = max(16, min(48, int(_env_switch("STT_OPUS_KBPS", "24"))))
        started = time.perf_counter()
        out = io.BytesIO()
        container = av.open(out, "w", format="ogg")
        stream = container.add_stream("libopus", rate=rate)
        ctx = getattr(stream, "cctx", stream)
        ctx.bit_rate = kbps * 1000
        try:  # encoder effort: 10 (library default) is 4-5x slower than 5 for about 6% smaller files
            ctx.options = {"compression_level": str(max(0, min(10, int(_env_switch("STT_OPUS_COMPLEXITY", "5")))))}
        except Exception:
            pass
        try:
            ctx.layout = "mono"
        except Exception:
            pass
        frame = av.AudioFrame.from_ndarray(data.reshape(1, -1), format="s16", layout="mono")
        frame.sample_rate = rate
        for packet in stream.encode(frame):
            container.mux(packet)
        for packet in stream.encode(None):
            container.mux(packet)
        container.close()
        opus = out.getvalue()
        encode_ms = int((time.perf_counter() - started) * 1000)
        if _env_switch("STT_OPUS_CHECK", "fast").strip().lower() != "full":
            per_second = len(opus) / max(0.1, len(data) / rate)
            if opus[:4] != b"OggS" or not 400 <= per_second <= 12000:
                log.warning("STT: Opus size check failed, sending FLAC instead.")
                return None
            log.info("STT upload: WAV %d KB -> Opus %d KB (%d kbps, encode %d ms)", len(wav) // 1024, len(opus) // 1024, kbps, encode_ms)
            return opus
        # STT_OPUS_CHECK=full: decode again, length and loudness must match the original
        dec = av.open(io.BytesIO(opus))
        resampler = av.AudioResampler(format="s16", layout="mono", rate=rate)
        parts = []
        for fr in dec.decode(audio=0):
            for g in resampler.resample(fr):
                parts.append(g.to_ndarray().reshape(-1))
        for g in resampler.resample(None):
            parts.append(g.to_ndarray().reshape(-1))
        dec.close()
        back = np.concatenate(parts).astype("float64")
        orig = data.astype("float64")
        if abs(len(back) - len(orig)) > rate * 0.15:
            log.warning("STT: Opus length check failed, sending FLAC instead.")
            return None
        a, b = float(np.sqrt(np.mean(orig ** 2))) + 1e-9, float(np.sqrt(np.mean(back ** 2)))
        if not (0.7 <= b / a <= 1.3):
            log.warning("STT: Opus loudness check failed, sending FLAC instead.")
            return None
        if len(opus) >= len(wav) // 2:
            return None
        log.info("STT upload: WAV %d KB -> Opus %d KB (%d kbps, checked)", len(wav) // 1024, len(opus) // 1024, kbps)
        return opus
    except Exception as exc:
        log.warning("STT: Opus failed (%s), sending FLAC instead.", exc)
        return None


def _warm_audio_library() -> None:
    try:
        import av  # noqa: F401  (loading it takes about 0.2-0.9 s the first time)
    except Exception:
        pass


if _env_switch("STT_CODEC", "flac").strip().lower() == "opus":
    import threading
    threading.Thread(target=_warm_audio_library, daemon=True).start()


def transcribe_audio(audio: bytes, filename: str = "answer.webm", content_type: str = "audio/webm", hint: str = "") -> str:
    """Convert recorded audio to text. Returns an empty string for silence."""
    if not audio:
        raise VoiceError("Audio is empty.")
    if len(audio) > MAX_AUDIO_BYTES:
        raise VoiceError(f"Audio is too large (limit {Settings().MAX_AUDIO_MB} MB).")
    base_type = (content_type or "").split(";")[0].strip().lower()
    if base_type and base_type not in ALLOWED_AUDIO_TYPES:
        raise VoiceError(f"Unsupported audio type: {base_type}")

    provider = _setting("STT_PROVIDER", "openai").strip().lower()
    providers = [provider]
    other = "groq" if provider == "openai" else "openai"
    if (Settings().GROQ_API_KEY if other == "groq" else Settings().OPENAI_API_KEY):
        providers.append(other)  # fallback when the first provider is unreachable
    up_audio, up_name, up_type = audio, filename, base_type or "audio/webm"
    if base_type in ("audio/wav", "audio/x-wav"):
        opus = _wav_to_opus(audio)
        if opus:
            up_audio, up_name, up_type = opus, "answer.ogg", "audio/ogg"
        else:
            flac = _wav_to_flac(audio)
            if flac:
                up_audio, up_name, up_type = flac, "answer.flac", "audio/flac"
    last_error: Exception | None = None
    for name in providers:
        model = (
            _setting("GROQ_STT_MODEL", "whisper-large-v3-turbo") if name == "groq"
            else _setting("OPENAI_STT_MODEL", "gpt-4o-mini-transcribe")
        )
        try:
            extra = {"prompt": hint} if hint else {}
            call_started = time.perf_counter()
            raw = _client(name).with_options(timeout=Timeout(25.0, connect=5.0), max_retries=1).audio.transcriptions.with_raw_response.create(
                model=model,
                file=(up_name, up_audio, up_type),
                language="en",
                temperature=0,
                **extra,
            )
            result = raw.parse()
            took = time.perf_counter() - call_started
            try:
                processing = float(raw.headers.get("openai-processing-ms", "")) / 1000.0  # STT_TIMING: how long the provider itself worked
            except (TypeError, ValueError):
                processing = None
            if processing is None:
                log.info("STT %s: %d KB in %.2f s", name, len(audio) // 1024, took)
            else:
                log.info("STT %s: %d KB in %.2f s (provider processing %.2f s, upload + network + waiting %.2f s)",
                         name, len(audio) // 1024, took, processing, max(0.0, took - processing))
            return _clean_transcript(getattr(result, "text", "") or "", hint)
        except Exception as exc:  # network or provider errors
            last_error = exc
            log.warning("Speech-to-text failed on %s: %s", name, exc)
    raise VoiceError(f"Speech-to-text failed: {last_error}") from last_error


_SARVAM_HTTP = None


def _sarvam_http():
    """One shared HTTP client for Sarvam: keeps the TLS connection open between questions."""
    global _SARVAM_HTTP
    if _SARVAM_HTTP is None:
        _SARVAM_HTTP = httpx.Client(
            verify=_SSL_CONTEXT,
            timeout=httpx.Timeout(connect=4.0, read=8.0, write=6.0, pool=4.0),
            limits=httpx.Limits(keepalive_expiry=3.0),  # drop idle connections quickly: no stale reuse
        )
    return _SARVAM_HTTP


def _sarvam_http_reset():
    global _SARVAM_HTTP
    try:
        if _SARVAM_HTTP is not None:
            _SARVAM_HTTP.close()
    except Exception:
        pass
    _SARVAM_HTTP = None


def _sarvam_speech(text: str) -> bytes:
    """Convert text to WAV audio bytes using Sarvam TTS (the paid main voice)."""
    text = (text or "").strip()
    if not text:
        raise VoiceError("Text is empty.")
    if len(text) > MAX_TTS_CHARS:
        raise VoiceError(f"Text is too long for TTS (limit {MAX_TTS_CHARS} characters).")

    api_key = _setting("SARVAM_API_KEY")
    if not api_key:
        raise VoiceError("SARVAM_API_KEY is not set in .env")

    payload = {
        "text": text,
        "target_language_code": _setting("SARVAM_LANGUAGE", "en-IN"),
        "speaker": _speaker_for(_setting("SARVAM_TTS_MODEL", "bulbul:v4-flash")),
        "model": _setting("SARVAM_TTS_MODEL", "bulbul:v4-flash"),
    }
    headers = {"api-subscription-key": api_key, "Content-Type": "application/json"}
    response = None
    last_error: Exception | None = None
    for attempt in range(1, TTS_ATTEMPTS + 1):
        try:
            response = _sarvam_http().post(SARVAM_TTS_URL, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            last_error = exc
            response = None
            _sarvam_http_reset()  # a stale connection: open a fresh one on the retry
        else:
            if response.status_code != 429 and response.status_code < 500:
                break
        if attempt < TTS_ATTEMPTS:
            time.sleep(0.6 * attempt)
    if response is None:
        raise VoiceError(f"Text-to-speech request failed: {last_error}") from last_error
    if response.status_code != 200:
        raise VoiceError(f"Text-to-speech failed ({response.status_code}): {response.text[:300]}")

    audios = response.json().get("audios") or []
    if not audios:
        raise VoiceError("Text-to-speech returned no audio.")
    return _join_audio_chunks([base64.b64decode(a) for a in audios])


# ---- streaming voice (Sarvam /text-to-speech/stream): audio pieces are forwarded while Sarvam is still generating ----
SARVAM_STREAM_URL = SARVAM_TTS_URL + "/stream"
_SARVAM_ASYNC = None


def _sarvam_async():
    """One shared async client for streaming; the connection stays open for 25 s so the next question reuses it."""
    global _SARVAM_ASYNC
    if _SARVAM_ASYNC is None:
        _SARVAM_ASYNC = httpx.AsyncClient(
            verify=_SSL_CONTEXT,
            timeout=httpx.Timeout(connect=4.0, read=8.0, write=6.0, pool=4.0),
            limits=httpx.Limits(keepalive_expiry=25.0),
        )
    return _SARVAM_ASYNC


async def _sarvam_async_reset() -> None:
    global _SARVAM_ASYNC
    old, _SARVAM_ASYNC = _SARVAM_ASYNC, None
    if old is not None:
        try:
            await old.aclose()
        except Exception:
            pass


async def warm_sarvam() -> None:
    """Opens (or refreshes) the connection to Sarvam while an answer is being processed. Free, never raises."""
    try:
        await _sarvam_async().head("https://api.sarvam.ai/", timeout=3.0)
    except Exception:
        pass


def _wav_pcm_start(buf: bytes):
    """(sample rate, offset of the first sample) once the WAV header is complete, None while more bytes are needed."""
    if len(buf) < 12:
        return None
    if buf[:4] != b"RIFF" or buf[8:12] != b"WAVE":
        raise VoiceError("The streamed audio is not a WAV file.")
    pos, rate = 12, None
    while pos + 8 <= len(buf):
        cid, size = buf[pos:pos + 4], int.from_bytes(buf[pos + 4:pos + 8], "little")
        if cid == b"fmt ":
            if pos + 8 + 16 > len(buf):
                return None
            tag = int.from_bytes(buf[pos + 8:pos + 10], "little")
            channels = int.from_bytes(buf[pos + 10:pos + 12], "little")
            rate = int.from_bytes(buf[pos + 12:pos + 16], "little")
            bits = int.from_bytes(buf[pos + 22:pos + 24], "little")
            if channels != 1 or bits != 16 or tag not in (1, 0xFFFE):
                raise VoiceError(f"Unsupported streamed audio format (channels {channels}, bits {bits}).")
        elif cid == b"data":
            if rate is None:
                raise VoiceError("The streamed WAV has no format chunk.")
            return rate, pos + 8
        pos += 8 + size + (size & 1)
    return None


class SpeechStream:
    """Mono 16-bit PCM pieces of one spoken text. Use pieces() once, then aclose()."""

    def __init__(self, response, source, rate: int, first: bytes):
        self._response, self._source, self.rate, self._first = response, source, rate, first

    async def pieces(self):
        carry = b""

        async def feed():
            if self._first:
                yield self._first
            async for piece in self._source:
                yield piece

        async for piece in feed():
            data = carry + piece
            cut = len(data) - (len(data) & 1)  # a sample is 2 bytes: never split one between two pieces
            carry = data[cut:]
            if cut:
                yield data[:cut]

    async def aclose(self) -> None:
        try:
            await self._response.aclose()
        except Exception:
            pass


async def open_speech_stream(text: str) -> SpeechStream:
    """Starts Sarvam streaming TTS and returns once the WAV header has arrived. Raises VoiceError on any problem."""
    text = (text or "").strip()
    if not text:
        raise VoiceError("Text is empty.")
    if len(text) > MAX_TTS_CHARS:
        raise VoiceError(f"Text is too long for TTS (limit {MAX_TTS_CHARS} characters).")
    api_key = _setting("SARVAM_API_KEY")
    if not api_key:
        raise VoiceError("SARVAM_API_KEY is not set in .env")
    model = _setting("SARVAM_TTS_MODEL", "bulbul:v4-flash")
    language = _setting("SARVAM_LANGUAGE", "en-IN")
    body = {
        "text": text, "target_language_code": language, "language_code": language,
        "speaker": _speaker_for(model), "model": model,
        "output_audio_codec": "wav", "speech_sample_rate": 24000,
    }
    headers = {"api-subscription-key": api_key, "Content-Type": "application/json"}
    response, last_error = None, None
    for attempt in (1, 2):  # the second try opens a fresh connection (the first one may have gone stale)
        client = _sarvam_async()
        try:
            response = await client.send(client.build_request("POST", SARVAM_STREAM_URL, json=body, headers=headers), stream=True)
            break
        except httpx.HTTPError as exc:
            last_error = exc
            await _sarvam_async_reset()
    if response is None:
        raise VoiceError(f"Streaming text-to-speech request failed: {last_error}")
    try:
        if response.status_code != 200:
            detail = (await response.aread())[:200]
            raise VoiceError(f"Streaming text-to-speech failed ({response.status_code}): {detail!r}")
        source = response.aiter_bytes()
        buf = b""
        async for piece in source:
            buf += piece
            found = _wav_pcm_start(buf)
            if found:
                rate, offset = found
                return SpeechStream(response, source, rate, buf[offset:])
            if len(buf) > 16384:
                break
        raise VoiceError("Streaming text-to-speech returned no audio.")
    except VoiceError:
        await response.aclose()
        raise
    except Exception as exc:
        await response.aclose()
        raise VoiceError(f"Streaming text-to-speech failed: {exc}") from exc


# ---- gTTS fallback (used only when Sarvam fails)

def _gtts_mp3(text: str) -> bytes:
    try:
        from gtts import gTTS
    except ImportError as exc:
        raise VoiceError("gTTS is not installed. Run: uv add gTTS miniaudio") from exc
    try:
        buffer = io.BytesIO()
        gTTS(text=text, lang="en", tld=_setting("GTTS_TLD", "co.in") or "co.in").write_to_fp(buffer)
        return buffer.getvalue()
    except Exception as exc:  # gTTS has no stable error type: network, blocked or rate limited
        raise VoiceError(f"gTTS failed: {exc}") from exc


def _mp3_to_wav(mp3: bytes) -> bytes:
    """The browser and the usage tracker expect WAV, so the MP3 from gTTS is converted."""
    try:
        import miniaudio
    except ImportError as exc:
        raise VoiceError("miniaudio is not installed. Run: uv add gTTS miniaudio") from exc
    try:
        decoded = miniaudio.decode(mp3, output_format=miniaudio.SampleFormat.SIGNED16, nchannels=1, sample_rate=24000)
        out = io.BytesIO()
        with wave.open(out, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(24000)
            wav.writeframes(decoded.samples.tobytes())
        return out.getvalue()
    except Exception as exc:
        raise VoiceError(f"Could not convert the gTTS audio: {exc}") from exc


def _gtts_speech(text: str) -> bytes:
    return _mp3_to_wav(_gtts_mp3(text))


def synthesize_speech_with_source(text: str) -> tuple[bytes, str]:
    """Returns (wav bytes, "sarvam" or "gtts"). gTTS is tried only when Sarvam raised a VoiceError."""
    try:
        return _sarvam_speech(text), "sarvam"
    except VoiceError as primary:
        if _setting("TTS_FALLBACK", "gtts").strip().lower() != "gtts" or not (text or "").strip():
            raise
        log.warning("Sarvam text-to-speech failed (%s). Using gTTS for this line.", primary)
        try:
            return _gtts_speech(text.strip()), "gtts"
        except VoiceError as fallback:
            raise VoiceError(f"{primary}; fallback also failed: {fallback}") from fallback


def synthesize_speech(text: str) -> bytes:
    """Convert text to WAV audio bytes (Sarvam, with the gTTS fallback)."""
    return synthesize_speech_with_source(text)[0]


def _join_audio_chunks(chunks: list[bytes]) -> bytes:
    """Sarvam splits longer text into several audio chunks. Joins them into one WAV (one header, all samples)."""
    import io
    import logging
    import wave

    if len(chunks) == 1:
        return chunks[0]
    logging.getLogger(__name__).info("Sarvam returned %d audio chunks; joining them", len(chunks))
    try:
        params, frames = None, []
        for chunk in chunks:
            with wave.open(io.BytesIO(chunk), "rb") as wav:
                this = (wav.getnchannels(), wav.getsampwidth(), wav.getframerate())
                if params is None:
                    params = this
                elif this != params:
                    raise ValueError("chunks have different audio formats")
                frames.append(wav.readframes(wav.getnframes()))
        out = io.BytesIO()
        with wave.open(out, "wb") as wav:
            wav.setnchannels(params[0])
            wav.setsampwidth(params[1])
            wav.setframerate(params[2])
            wav.writeframes(b"".join(frames))
        return out.getvalue()
    except (wave.Error, EOFError, ValueError):
        return b"".join(chunks)
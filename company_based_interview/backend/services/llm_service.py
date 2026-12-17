"""Single entry point for LLM providers. Switching providers only touches this file."""
import csv
import logging
import os
import threading
import time
from pathlib import Path

import httpx
from openai import APIConnectionError, APITimeoutError, OpenAI, RateLimitError, Timeout

from backend.core.config import settings

log = logging.getLogger(__name__)

_clients: dict[str, OpenAI] = {}
_usage_lock = threading.Lock()
_totals = {"calls": 0, "prompt": 0, "completion": 0, "usd": 0.0, "latency_ms": 0}


GROQ_PRICES_USD_PER_1M = {  # (input, output) per 1M tokens, Groq on-demand prices
    "llama-3.1-8b-instant": (0.05, 0.08),
    "openai/gpt-oss-20b": (0.075, 0.30),
    "openai/gpt-oss-120b": (0.15, 0.60),
    "llama-3.3-70b-versatile": (0.59, 0.79),
}


def groq_prices(model: str) -> tuple[float, float]:
    """Known Groq models use the table above; any other model uses PRICE_GROQ_* from .env."""
    known = GROQ_PRICES_USD_PER_1M.get((model or "").strip())
    if known:
        return known
    return settings.PRICE_GROQ_INPUT_USD_PER_1M, settings.PRICE_GROQ_OUTPUT_USD_PER_1M


def default_provider() -> str:
    """Provider for the interview-time LLM calls (answer evaluation and follow-ups): LLM_PROVIDER in .env."""
    value = str(getattr(settings, "LLM_PROVIDER", "openai") or "openai").strip().lower()
    return value if value in ("groq", "openai") else "openai"


def groq_reasoning_kwargs(provider: str, model: str) -> dict:
    """gpt-oss models think before answering; low effort keeps the reply fast and cheap."""
    if provider == "groq" and "gpt-oss" in (model or "").lower():
        return {"extra_body": {"reasoning_effort": "low"}}
    return {}


def _price_per_1m(provider: str) -> tuple[float, float]:
    if provider == "groq":
        return groq_prices(settings.GROQ_MODEL)
    return settings.PRICE_LLM_INPUT_USD_PER_1M, settings.PRICE_LLM_OUTPUT_USD_PER_1M


def usage_snapshot() -> dict:
    """Running totals of all LLM calls since the server started. Subtract two snapshots to get one job."""
    with _usage_lock:
        return dict(_totals)


def usage_difference(before: dict, after: dict) -> dict:
    out = {k: after[k] - before[k] for k in after}
    out["inr"] = out["usd"] * settings.USD_TO_INR_RATE
    return out


def _log_usage(provider: str, model: str, response, elapsed_s: float) -> None:
    """Never raises: logging must not break a call."""
    try:
        usage = getattr(response, "usage", None)
        prompt = int(getattr(usage, "prompt_tokens", 0) or 0)
        completion = int(getattr(usage, "completion_tokens", 0) or 0)
        in_price, out_price = _price_per_1m(provider)
        usd = prompt * in_price / 1e6 + completion * out_price / 1e6
        latency_ms = int(elapsed_s * 1000)
        with _usage_lock:
            _totals["calls"] += 1
            _totals["prompt"] += prompt
            _totals["completion"] += completion
            _totals["usd"] += usd
            _totals["latency_ms"] += latency_ms
        log.info("LLM call provider=%s model=%s prompt_tokens=%d completion_tokens=%d latency_ms=%d cost_usd=%.6f cost_inr=%.4f",
                 provider, model, prompt, completion, latency_ms, usd, usd * settings.USD_TO_INR_RATE)
        path = Path(settings.LOG_DIR) / "llm_calls.csv"
        path.parent.mkdir(parents=True, exist_ok=True)
        new_file = not path.exists()
        with _usage_lock, open(path, "a", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            if new_file:
                writer.writerow(["time", "provider", "model", "prompt_tokens", "completion_tokens", "latency_ms", "cost_usd", "cost_inr"])
            writer.writerow([time.strftime("%Y-%m-%d %H:%M:%S"), provider, model, prompt, completion, latency_ms,
                             round(usd, 6), round(usd * settings.USD_TO_INR_RATE, 4)])
    except Exception:
        log.exception("Could not log LLM usage")


def _http_client():
    """Keeps HTTPS connections open between calls. The default drops idle ones after 5 s, so an answer paid for a new handshake."""
    limits = httpx.Limits(max_connections=100, max_keepalive_connections=20, keepalive_expiry=float(os.getenv("API_KEEPALIVE_S", "40") or 40))
    try:
        from openai import DefaultHttpxClient
        return DefaultHttpxClient(limits=limits)
    except ImportError:
        return httpx.Client(limits=limits, follow_redirects=True, timeout=Timeout(45.0, connect=5.0))


def warm_connections(names) -> dict:
    """Opens or refreshes the HTTPS connection to each provider. Returns {provider: milliseconds}. Never raises."""
    out = {}
    for name in names:
        started = time.perf_counter()
        try:
            client = _client(name)
            base = str(client.base_url).rstrip("/")
            origin = base.rsplit("/v1", 1)[0] if "/v1" in base else base
            client._client.head(origin + "/", timeout=4.0)
            out[name] = int((time.perf_counter() - started) * 1000)
        except Exception:
            pass
    return out


def _client(provider: str) -> OpenAI:
    if provider not in _clients:
        if provider == "groq":
            key, base_url = settings.GROQ_API_KEY, settings.GROQ_BASE_URL
        elif provider == "openai":
            key, base_url = settings.OPENAI_API_KEY, None
        else:
            raise ValueError(f"Unknown provider: {provider}")
        if not key:
            raise RuntimeError(f"{provider.upper()}_API_KEY is not set in .env.")
        _clients[provider] = OpenAI(api_key=key, base_url=base_url, timeout=Timeout(45.0, connect=5.0), max_retries=1,
                                    http_client=_http_client())
    return _clients[provider]


def list_models(provider: str = "groq") -> list[str]:
    return sorted(m.id for m in _client(provider).models.list().data)


def _chat_json_once(system: str, user: str, provider: str = "openai", temperature: float = 0.1,
              retries: int = 4) -> str:
    """One call in JSON mode. Returns the raw JSON string. Waits and retries on 429 (rate limit)."""
    model = settings.GROQ_MODEL if provider == "groq" else settings.OPENAI_LLM_MODEL
    if not model:
        raise RuntimeError(f"{provider.upper()}_MODEL is not set in .env.")

    for attempt in range(1, retries + 1):
        try:
            started = time.monotonic()
            response = _client(provider).chat.completions.create(
                model=model,
                temperature=temperature,
                response_format={"type": "json_object"},
                **groq_reasoning_kwargs(provider, model),
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            )
            _log_usage(provider, model, response, time.monotonic() - started)
            return response.choices[0].message.content or "{}"
        except RateLimitError:
            if attempt == retries:
                raise
            wait = 20 * attempt
            log.warning("Rate limit (429). Waiting %s sec before retry (%d/%d)...", wait, attempt, retries)
            time.sleep(wait)
    return "{}"


def other_provider(provider: str) -> str | None:
    """The other LLM provider, if it is set up in .env (used when the first one cannot be reached)."""
    if provider == "groq":
        ok = bool(getattr(settings, "OPENAI_API_KEY", "") and getattr(settings, "OPENAI_LLM_MODEL", ""))
        return "openai" if ok else None
    ok = bool(getattr(settings, "GROQ_API_KEY", "") and getattr(settings, "GROQ_MODEL", ""))
    return "groq" if ok else None


def chat_json(system: str, user: str, provider: str = "openai", temperature: float = 0.1, retries: int = 4) -> str:
    """One call in JSON mode. If the provider cannot be reached, the other provider is tried once."""
    try:
        return _chat_json_once(system, user, provider, temperature, retries)
    except (APIConnectionError, APITimeoutError) as exc:
        other = other_provider(provider)
        if other is None:
            raise
        log.warning("%s could not be reached (%s). Trying %s once.", provider, type(exc).__name__, other)
        return _chat_json_once(system, user, other, temperature, retries)
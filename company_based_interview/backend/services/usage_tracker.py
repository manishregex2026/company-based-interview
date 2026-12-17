"""Per-interview usage log: latency, cost and who spent how much time.

Events are appended to logs/interviews/interview_<id>.events.jsonl while the interview runs.
When the interview is over, finalize() writes interview_<id>.json and interview_<id>.txt and refreshes
logs/interview_summary.csv. Nothing here may ever break an interview: every public function swallows its errors.
No audio is stored, only sizes, durations and timings.
"""
import contextvars
import csv
import json
import logging
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

from sqlalchemy import select

from backend.core.config import Settings

log = logging.getLogger(__name__)

_session_ctx: contextvars.ContextVar[str | None] = contextvars.ContextVar("usage_session_id", default=None)
_lock = threading.Lock()


def _settings() -> Settings:
    return Settings()


def interviews_dir() -> Path:
    path = Path(_settings().LOG_DIR) / "interviews"
    path.mkdir(parents=True, exist_ok=True)
    return path


def bind(session_id: str) -> None:
    """Remember the interview of the current request or socket, so voice calls can log without extra arguments."""
    _session_ctx.set(str(session_id))


def record(kind: str, session_id: str | None = None, **fields) -> None:
    """Append one event (tts, stt, llm, answer, end) to the interview's event file."""
    try:
        sid = str(session_id) if session_id else _session_ctx.get()
        if not sid:
            return
        event = {"ts": round(time.time(), 3), "kind": kind, **fields}
        line = json.dumps(event, ensure_ascii=False, default=str)
        with _lock:
            with open(interviews_dir() / f"interview_{sid}.events.jsonl", "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
    except Exception:
        log.exception("Could not write a usage event")


def report_exists(sid: str) -> bool:
    return (interviews_dir() / f"interview_{sid}.json").exists()


def _read_events(sid: str) -> list[dict]:
    path = interviews_dir() / f"interview_{sid}.events.jsonl"
    if not path.exists():
        return []
    events = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    return events


# ---- prices

def _stt_label() -> str:
    return "Groq Whisper" if str(_settings().STT_PROVIDER).lower() == "groq" else "OpenAI Whisper"


def _llm_price_pair(s) -> tuple[float, float]:
    from backend.services.llm_service import default_provider, groq_prices

    if default_provider() == "groq":
        return groq_prices(s.GROQ_MODEL)
    return s.PRICE_LLM_INPUT_USD_PER_1M, s.PRICE_LLM_OUTPUT_USD_PER_1M


def _provider_costs(p: dict, cost: dict) -> dict:
    """Splits the LLM and STT cost by the provider that really served them (LLM_PROVIDER / STT_PROVIDER)."""
    out = {name: {"llm_usd": 0.0, "stt_usd": 0.0} for name in ("openai", "groq")}
    out[p["llm_provider"] if p["llm_provider"] in out else "openai"]["llm_usd"] = cost["openai_llm_usd"]
    out[p["stt_provider"] if p["stt_provider"] in out else "openai"]["stt_usd"] = cost["openai_stt_usd"]
    for block in out.values():
        block["total_usd"] = round(block["llm_usd"] + block["stt_usd"], 6)
        block["total_inr"] = round(block["total_usd"] * p["usd_to_inr"], 4)
    out["groq"]["llm_model"] = p["llm_model"] if p["llm_provider"] == "groq" else None
    out["groq"]["stt_model"] = p["stt_model"] if p["stt_provider"] == "groq" else None
    return out


def _provider_sum(c: dict, key: str) -> float:
    return sum(float(c[name].get(key, 0.0) or 0.0) for name in ("openai", "groq") if name in c)


def _provider_models(s) -> dict:
    from backend.services.llm_service import default_provider

    llm_provider = default_provider()
    stt_provider = str(getattr(s, "STT_PROVIDER", "openai") or "openai").lower()
    return {
        "llm_provider": llm_provider,
        "llm_model": (s.GROQ_MODEL if llm_provider == "groq" else s.OPENAI_LLM_MODEL) or "",
        "stt_provider": stt_provider,
        "stt_model": (s.GROQ_STT_MODEL if stt_provider == "groq" else s.OPENAI_STT_MODEL) or "",
    }


def _provider_inr(summary: dict) -> dict:
    rate = summary["prices_used"]["usd_to_inr"] or 0.0
    c = summary["cost_by_provider"]
    return {"groq": c["groq"]["total_usd"] * rate, "openai": c["openai"]["total_usd"] * rate, "sarvam": c["sarvam"]["tts_inr"]}


def _prices() -> dict:
    s = _settings()
    return {
        "llm_input_usd_per_1m": _llm_price_pair(s)[0],
        "llm_output_usd_per_1m": _llm_price_pair(s)[1],
        "stt_usd_per_minute": (
            getattr(s, "PRICE_GROQ_STT_USD_PER_MINUTE", 0.000667)
            if str(getattr(s, "STT_PROVIDER", "openai")).lower() == "groq" else s.PRICE_STT_USD_PER_MINUTE
        ),
        "tts_inr_per_10k_chars": s.PRICE_TTS_INR_PER_10K_CHARS,
        "usd_to_inr": s.USD_TO_INR_RATE,
        **_provider_models(s),
    }


def _llm_usd(p: dict, prompt: int, completion: int) -> float:
    return prompt * p["llm_input_usd_per_1m"] / 1e6 + completion * p["llm_output_usd_per_1m"] / 1e6


def _stt_usd(p: dict, seconds: float) -> float:
    return seconds / 60.0 * p["stt_usd_per_minute"]


def _tts_inr(p: dict, chars: int) -> float:
    return chars * p["tts_inr_per_10k_chars"] / 10000.0


# ---- summary

def _empty_turn() -> dict:
    return {
        "tts": {"calls": 0, "chars": 0, "latency_ms": 0, "playback_s": 0.0},
        "stt": {"calls": 0, "audio_s": 0.0, "latency_ms": 0},
        "llm": {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "latency_ms": 0, "attempts": 0,
                "decision_calls": 0, "background_calls": 0, "background_ms": 0},
        "answered_at": None,
        "answer_mode": None,
        "tts_sent_at": None,
        "reply_latency": None,
    }


def _cost_block(p: dict, turn: dict) -> dict:
    llm = _llm_usd(p, turn["llm"]["prompt_tokens"], turn["llm"]["completion_tokens"])
    stt = _stt_usd(p, turn["stt"]["audio_s"])
    tts_inr = _tts_inr(p, turn["tts"]["chars"])
    tts_usd = tts_inr / p["usd_to_inr"] if p["usd_to_inr"] else 0.0
    total_usd = llm + stt + tts_usd
    return {
        "openai_llm_usd": round(llm, 6),
        "openai_stt_usd": round(stt, 6),
        "sarvam_tts_inr": round(tts_inr, 4),
        "sarvam_tts_usd": round(tts_usd, 6),
        "total_usd": round(total_usd, 6),
        "total_inr": round(total_usd * p["usd_to_inr"], 4),
    }


def _add_turn(total: dict, turn: dict) -> None:
    for group in ("tts", "stt", "llm"):
        for key, value in turn[group].items():
            total[group][key] += value


def build_summary(db, session) -> dict:
    from backend.models.interview_runtime import ClosingNote, SessionQuestion  # local import avoids a cycle

    sid = str(session.id)
    cfg = session.config
    p = _prices()
    events = _read_events(sid)

    sqs = list(db.scalars(select(SessionQuestion).where(SessionQuestion.session_id == session.id).order_by(SessionQuestion.order_index)))
    originals = [s for s in sqs if not s.is_followup]
    number_of = {}
    for s in sqs:
        number_of[s.id] = sum(1 for o in sqs if o.order_index < s.order_index) + 1  # follow-ups count as questions

    turns: dict[tuple[int, bool], dict] = {}
    other = {"greeting": _empty_turn(), "ready_check": _empty_turn(), "closing": _empty_turn()}
    ended_reason = None
    for ev in events:
        kind = ev.get("kind")
        if kind == "end":
            ended_reason = ev.get("reason")
            continue
        purpose = ev.get("purpose")
        key = (int(ev["number"]), bool(ev.get("is_followup"))) if ev.get("number") else None
        if key is not None:
            bucket = turns.setdefault(key, _empty_turn())
        elif purpose in ("greeting",):
            bucket = other["greeting"]
        elif purpose in ("ready",):
            bucket = other["ready_check"]
        else:
            bucket = other["closing"]
        if kind == "tts":
            bucket["tts"]["calls"] += 1
            bucket["tts"]["chars"] += int(ev.get("chars", 0))
            bucket["tts"]["latency_ms"] += int(ev.get("latency_ms", 0))
            bucket["tts"]["playback_s"] += float(ev.get("audio_seconds", 0.0))
            bucket["tts_sent_at"] = ev["ts"] + 0.0
            bucket["tts_playback_s_last"] = float(ev.get("audio_seconds", 0.0))
        elif kind == "stt":
            bucket["stt"]["calls"] += 1
            bucket["stt"]["audio_s"] += float(ev.get("audio_seconds", 0.0))
            bucket["stt"]["latency_ms"] += int(ev.get("latency_ms", 0))
            if purpose == "answer" or key is not None:
                bucket["answered_at"] = float(ev.get("received_at", ev["ts"]))
                bucket["answer_mode"] = "voice"
        elif kind == "llm":
            bucket["llm"]["calls"] += 1
            bucket["llm"]["prompt_tokens"] += int(ev.get("prompt_tokens", 0))
            bucket["llm"]["completion_tokens"] += int(ev.get("completion_tokens", 0))
            if ev.get("stage") == "background":  # runs while the candidate already hears the next question: not a waiting time
                bucket["llm"]["background_calls"] += 1
                bucket["llm"]["background_ms"] += int(ev.get("latency_ms", 0))
            else:
                if ev.get("stage") == "decision":
                    bucket["llm"]["decision_calls"] += 1
                bucket["llm"]["latency_ms"] += int(ev.get("latency_ms", 0))
                bucket["llm"]["attempts"] += int(ev.get("attempts", 1))
        elif kind == "latency":
            bucket["reply_latency"] = {k: int(ev.get(k, 0)) for k in ("hear_ms", "think_ms", "voice_ms", "total_ms")}
        elif kind == "answer":
            bucket["answered_at"] = float(ev["ts"])
            bucket["answer_mode"] = ev.get("mode")

    questions_out = []
    totals = _empty_turn()
    candidate_total = candidate_audio = candidate_think = 0.0
    for s in sqs:
        key = (number_of[s.id], bool(s.is_followup))
        turn = turns.get(key) or _empty_turn()
        _add_turn(totals, turn)
        wait = audio = think = 0.0
        if turn["tts_sent_at"] is not None and turn["answered_at"] is not None:
            asked_done = turn["tts_sent_at"] + turn.get("tts_playback_s_last", 0.0)
            wait = max(0.0, turn["answered_at"] - asked_done)
            audio = min(turn["stt"]["audio_s"], wait)
            think = max(0.0, wait - audio)
        candidate_total += wait
        candidate_audio += audio
        candidate_think += think
        ev_row = s.evaluation
        questions_out.append({
            "number": key[0],
            "is_followup": key[1],
            "question": s.question_text,
            "answer": (s.answer.transcript if s.answer else None),
            "score": float(ev_row.score) if ev_row is not None else None,
            "asked_at": s.asked_at.isoformat() if s.asked_at else None,
            "answered_at": s.answer.answered_at.isoformat() if s.answer and s.answer.answered_at else None,
            "answer_mode": turn["answer_mode"],
            "time_seconds": {
                "interviewer_speaking": round(turn["tts"]["playback_s"], 2),
                "candidate_total": round(wait, 2),
                "candidate_thinking": round(think, 2),
                "candidate_audio_streamed": round(audio, 2),
                "system_tts": round(turn["tts"]["latency_ms"] / 1000, 2),
                "system_stt": round(turn["stt"]["latency_ms"] / 1000, 2),
                "system_llm_evaluation": round(turn["llm"]["latency_ms"] / 1000, 2),
            },
            "latency_ms": {
                "tts": turn["tts"]["latency_ms"], "stt": turn["stt"]["latency_ms"], "llm": turn["llm"]["latency_ms"],
                "response_gap_after_answer": turn["stt"]["latency_ms"] + turn["llm"]["latency_ms"],
            },
            "real_latency_ms": turn.get("reply_latency"),
            "usage": {
                "tts_chars": turn["tts"]["chars"], "stt_audio_seconds": round(turn["stt"]["audio_s"], 2),
                "llm_prompt_tokens": turn["llm"]["prompt_tokens"], "llm_completion_tokens": turn["llm"]["completion_tokens"],
                "llm_attempts": turn["llm"]["attempts"],
            },
            "cost": _cost_block(p, turn),
        })
    for name, turn in other.items():
        _add_turn(totals, turn)

    other_out = {
        name: {
            "latency_ms": {"tts": t["tts"]["latency_ms"], "stt": t["stt"]["latency_ms"]},
            "interviewer_speaking_s": round(t["tts"]["playback_s"], 2),
            "usage": {"tts_chars": t["tts"]["chars"], "stt_audio_seconds": round(t["stt"]["audio_s"], 2)},
            "cost": _cost_block(p, t),
        }
        for name, t in other.items()
    }

    started, ended = session.started_at, session.ended_at
    wall = (ended - started).total_seconds() if started and ended else None
    interviewer_speaking = totals["tts"]["playback_s"]
    system_s = (totals["tts"]["latency_ms"] + totals["stt"]["latency_ms"] + totals["llm"]["latency_ms"]) / 1000
    notes = list(db.scalars(select(ClosingNote).where(ClosingNote.session_id == session.id).order_by(ClosingNote.created_at))) \
        if _table_exists(db, "closing_notes") else []

    waits = [(q["number"], q["is_followup"], q["real_latency_ms"]["total_ms"]) for q in questions_out if q.get("real_latency_ms")]
    reply_latency = {"count": len(waits)}
    if waits:
        slowest = max(waits, key=lambda w: w[2])
        fastest = min(waits, key=lambda w: w[2])
        reply_latency.update({
            "avg_ms": round(sum(w[2] for w in waits) / len(waits)), "min_ms": fastest[2], "max_ms": slowest[2],
            "slowest_question": f"Q{slowest[0]}" + (" follow-up" if slowest[1] else ""),
        })
    felt_events = [e for e in events if e.get("kind") == "felt"]  # FILLER_PHRASES
    felt_silence = {"count": len(felt_events)}
    if felt_events:
        firsts = [int(e.get("first_sound_ms", 0)) for e in felt_events]
        quiets = [int(e.get("longest_quiet_ms", 0)) for e in felt_events]
        felt_silence.update({
            "avg_first_sound_ms": round(sum(firsts) / len(firsts)), "max_first_sound_ms": max(firsts),
            "avg_longest_quiet_ms": round(sum(quiets) / len(quiets)), "max_longest_quiet_ms": max(quiets),
            "with_filler": sum(1 for e in felt_events if e.get("filler")),
        })
    total_cost = _cost_block(p, totals)
    return {
        "session_id": sid,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "candidate_profile_id": session.candidate_profile_id,
        "company": cfg.job_role.company.name if cfg.job_role.company is not None else None,
        "role": cfg.job_role.name,
        "levels": cfg.level_list,
        "planned_duration_minutes": cfg.duration_minutes,
        "started_at": started.isoformat() if started else None,
        "ended_at": ended.isoformat() if ended else None,
        "wall_clock_seconds": round(wall, 1) if wall is not None else None,
        "ended_reason": ended_reason or "completed",
        "questions_asked": len(originals),
        "followups_asked": len(sqs) - len(originals),
        "answered": sum(1 for s in originals if s.answer and (s.answer.transcript or "").strip()),
        "followups_answered": sum(1 for s in sqs if s.is_followup and s.answer and (s.answer.transcript or "").strip()),
        "closing_questions_from_candidate": [n.text for n in notes],
        "prices_used": p,
        "price_note": "STT cost is an estimate from audio length. Prices come from backend/core/config.py or .env (PRICE_*).",
        "time_split_seconds": {
            "candidate_total": round(candidate_total, 1),
            "candidate_thinking": round(candidate_think, 1),
            "candidate_audio_streamed": round(candidate_audio, 1),
            "interviewer_speaking": round(interviewer_speaking, 1),
            "system_processing": round(system_s, 1),
            "system_tts": round(totals["tts"]["latency_ms"] / 1000, 1),
            "system_stt": round(totals["stt"]["latency_ms"] / 1000, 1),
            "system_llm_evaluation": round(totals["llm"]["latency_ms"] / 1000, 1),
        },
        "usage_totals": {
            "tts_calls": totals["tts"]["calls"], "tts_chars": totals["tts"]["chars"],
            "stt_calls": totals["stt"]["calls"], "stt_audio_seconds": round(totals["stt"]["audio_s"], 1),
            "llm_calls": totals["llm"]["calls"], "llm_decision_calls": totals["llm"]["decision_calls"],
            "llm_background_calls": totals["llm"]["background_calls"], "llm_prompt_tokens": totals["llm"]["prompt_tokens"],
            "llm_completion_tokens": totals["llm"]["completion_tokens"],
        },
        "cost_by_provider": {
            **_provider_costs(p, total_cost),
            "sarvam": {"tts_inr": total_cost["sarvam_tts_inr"], "tts_usd": total_cost["sarvam_tts_usd"]},
        },
        "total_cost": {"usd": total_cost["total_usd"], "inr": total_cost["total_inr"]},
        "reply_latency": reply_latency,
        "felt_silence": felt_silence,
        "questions": questions_out,
        "greeting_ready_closing": other_out,
    }


def _table_exists(db, name: str) -> bool:
    from sqlalchemy import inspect

    try:
        return inspect(db.get_bind()).has_table(name)
    except Exception:
        return False


def _render_text(s: dict) -> str:
    out = []
    w = out.append
    w("INTERVIEW REPORT (usage, latency and cost)")
    w("=" * 78)
    w(f"Session        : {s['session_id']}")
    w(f"Company / Role : {s['company']} / {s['role']}   Levels: {s['levels']}")
    w(f"Candidate      : {s['candidate_profile_id']}")
    w(f"Started / Ended: {s['started_at']}  ->  {s['ended_at']}")
    w(f"Planned length : {s['planned_duration_minutes']} min   Real length: {s['wall_clock_seconds']} s   Ended by: {s['ended_reason']}")
    w(f"Questions      : {s['questions_asked']} asked, {s['followups_asked']} follow-ups, {s['answered']} answered")
    w("")
    t = s["time_split_seconds"]
    w("WHO TOOK HOW MUCH TIME (seconds)")
    w("-" * 78)
    w(f"Candidate total            : {t['candidate_total']:>8}   (thinking {t['candidate_thinking']}, audio streamed {t['candidate_audio_streamed']})")
    w(f"Interviewer speaking       : {t['interviewer_speaking']:>8}   (question audio length)")
    w(f"System processing          : {t['system_processing']:>8}   (TTS {t['system_tts']}, STT {t['system_stt']}, LLM {t['system_llm_evaluation']})")
    w("")
    u, c = s["usage_totals"], s["cost_by_provider"]
    pp = s["prices_used"]
    rl = s.get("reply_latency")
    if rl and rl.get("count"):
        w("REAL REPLY WAIT (candidate stops speaking -> next question is ready)")
        w("-" * 78)
        w(f"Average {rl['avg_ms']} ms, fastest {rl['min_ms']} ms, slowest {rl['max_ms']} ms ({rl['slowest_question']}), over {rl['count']} replies")
        w("")
    fs = s.get("felt_silence") or {}  # FILLER_PHRASES
    if fs.get("count"):
        w("FELT SILENCE (what the candidate heard after an answer ended)")
        w("-" * 78)
        w(f"First sound {fs['avg_first_sound_ms']} ms on average (max {fs['max_first_sound_ms']}), longest quiet gap {fs['avg_longest_quiet_ms']} ms on average (max {fs['max_longest_quiet_ms']}), filler phrases in {fs['with_filler']} of {fs['count']} replies")
        w("")
    w("WHO TOOK HOW MUCH COST")
    w("-" * 78)
    w(f"LLM  [{pp['llm_provider']}: {pp['llm_model']}] ({u['llm_calls']} calls, {u['llm_prompt_tokens']} in / {u['llm_completion_tokens']} out tokens): ${_provider_sum(c, 'llm_usd'):.6f}")
    w(f"STT  [{pp['stt_provider']}: {pp['stt_model']}] ({u['stt_calls']} calls, {u['stt_audio_seconds']} s audio, estimate): ${_provider_sum(c, 'stt_usd'):.6f}")
    w(f"Sarvam TTS  ({u['tts_calls']} calls, {u['tts_chars']} characters)                 : Rs {c['sarvam']['tts_inr']:.4f}  (${c['sarvam']['tts_usd']:.6f})")
    inr_by = _provider_inr(s)
    w(f"BY PROVIDER  Groq Rs {inr_by['groq']:.4f} (${c['groq']['total_usd']:.6f}) | Sarvam Rs {inr_by['sarvam']:.4f} | OpenAI Rs {inr_by['openai']:.4f} (${c['openai']['total_usd']:.6f})")
    w(f"TOTAL                                                       : ${s['total_cost']['usd']:.6f}  =  Rs {s['total_cost']['inr']:.4f}")
    w(f"(USD to INR rate used: {s['prices_used']['usd_to_inr']})")
    w("")
    w("PER QUESTION")
    w("-" * 78)
    for q in s["questions"]:
        tag = f"Q{q['number']}" + (" follow-up" if q["is_followup"] else "")
        ts, lt, ct = q["time_seconds"], q["latency_ms"], q["cost"]
        w(f"{tag}  score={q['score']}  mode={q['answer_mode']}")
        w(f"  Question : {q['question'][:150]}")
        w(f"  Answer   : {(q['answer'] or '(no answer)')[:150]}")
        w(f"  Time     : candidate {ts['candidate_total']} s (thinking {ts['candidate_thinking']}), interviewer speaking {ts['interviewer_speaking']} s")
        w(f"  Latency  : TTS {lt['tts']} ms, STT {lt['stt']} ms, LLM {lt['llm']} ms  -> wait after answer {lt['response_gap_after_answer']} ms")
        rl_q = q.get("real_latency_ms")
        if rl_q:
            w(f"  Real wait: {rl_q['total_ms']} ms after the answer  (listening {rl_q['hear_ms']} + thinking {rl_q['think_ms']} + voice {rl_q['voice_ms']})")
        w(f"  Tokens   : {q['usage']['llm_prompt_tokens']} in / {q['usage']['llm_completion_tokens']} out   TTS chars {q['usage']['tts_chars']}   STT audio {q['usage']['stt_audio_seconds']} s")
        w(f"  Cost     : LLM ${ct['openai_llm_usd']:.6f}  STT ${ct['openai_stt_usd']:.6f}  TTS Rs {ct['sarvam_tts_inr']:.4f}  total ${ct['total_usd']:.6f}")
        w("")
    w("GREETING, READY CHECK AND CLOSING")
    w("-" * 78)
    for name, b in s["greeting_ready_closing"].items():
        w(f"{name:<12}: TTS {b['latency_ms']['tts']} ms, STT {b['latency_ms']['stt']} ms, speaking {b['interviewer_speaking_s']} s, cost ${b['cost']['total_usd']:.6f}")
    if s["closing_questions_from_candidate"]:
        w("")
        w("Candidate's closing question(s):")
        for text in s["closing_questions_from_candidate"]:
            w(f"  - {text}")
    w("")
    w(s["price_note"])
    return "\n".join(out) + "\n"


CSV_FIELDS = [
    "session_id", "started_at", "company", "role", "levels", "planned_min", "real_seconds", "ended_reason",
    "questions", "followups", "answered", "candidate_seconds", "interviewer_speaking_seconds", "system_seconds",
    "llm_tokens_in", "llm_tokens_out", "stt_audio_seconds", "tts_chars", "openai_usd", "sarvam_inr", "total_usd", "total_inr",
    "groq_usd", "groq_inr", "llm_model", "stt_provider",
]


def _update_csv(s: dict) -> None:
    path = Path(_settings().LOG_DIR) / "interview_summary.csv"
    rows: dict[str, dict] = {}
    if path.exists():
        with open(path, newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                rows[row["session_id"]] = row
    t, u, c = s["time_split_seconds"], s["usage_totals"], s["cost_by_provider"]
    rows[s["session_id"]] = {
        "session_id": s["session_id"], "started_at": s["started_at"], "company": s["company"], "role": s["role"],
        "levels": ",".join(f"L{n}" for n in (s["levels"] or [])), "planned_min": s["planned_duration_minutes"],
        "real_seconds": s["wall_clock_seconds"], "ended_reason": s["ended_reason"], "questions": s["questions_asked"],
        "followups": s["followups_asked"], "answered": s["answered"], "candidate_seconds": t["candidate_total"],
        "interviewer_speaking_seconds": t["interviewer_speaking"], "system_seconds": t["system_processing"],
        "llm_tokens_in": u["llm_prompt_tokens"], "llm_tokens_out": u["llm_completion_tokens"],
        "stt_audio_seconds": u["stt_audio_seconds"], "tts_chars": u["tts_chars"], "openai_usd": c["openai"]["total_usd"],
        "sarvam_inr": c["sarvam"]["tts_inr"], "total_usd": s["total_cost"]["usd"], "total_inr": s["total_cost"]["inr"],
        "groq_usd": c["groq"]["total_usd"], "groq_inr": round(_provider_inr(s)["groq"], 4),
        "llm_model": f'{s["prices_used"]["llm_provider"]}:{s["prices_used"]["llm_model"]}',
        "stt_provider": s["prices_used"]["stt_provider"],
    }
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(rows.values())


# ---- logs/report.txt: one block per interview (summary line + detailed token and cost report)

_RULE_HEAVY = "═" * 72
_RULE_LIGHT = "─" * 72
_DOTS = "·" * 70
_RUPEE = "₹"
_UP, _DOWN, _DASH = "↑", "↓", "—"


def report_file_path() -> Path:
    path = Path(_settings().LOG_DIR)
    path.mkdir(parents=True, exist_ok=True)
    return path / "report.txt"


def _overall_score(db, session) -> float | None:
    try:
        from backend.services.report_service import build_report  # local import avoids a cycle

        return float(build_report(db, session).overall_score)
    except Exception:
        log.exception("Could not compute the score for the report log")
        return None


def _reply_latency_lines(s: dict) -> list[str]:
    """Lines for report.txt: the real wait after every answer."""
    rl = s.get("reply_latency") or {}
    fs = s.get("felt_silence") or {}
    felt_line = (f"  FELT SILENCE   first sound {fs['avg_first_sound_ms']} ms avg (max {fs['max_first_sound_ms']}) | longest quiet gap {fs['avg_longest_quiet_ms']} ms avg (max {fs['max_longest_quiet_ms']}) | filler in {fs['with_filler']}/{fs['count']}"
                 if fs.get("count") else "")
    if not rl.get("count"):
        return [felt_line, ""] if felt_line else []
    lines = [
        "  REPLY LATENCY (candidate stops speaking -> next question is ready)",
        f"  Average {rl['avg_ms']} ms | fastest {rl['min_ms']} ms | slowest {rl['max_ms']} ms ({rl['slowest_question']}) | {rl['count']} replies",
    ]
    for q in s["questions"]:
        item = q.get("real_latency_ms")
        if item:
            tag = f"Q{q['number']}" + (" follow-up" if q["is_followup"] else "")
            lines.append(f"  {tag:<14}{item['total_ms']:>7} ms   (listen {item['hear_ms']} + think {item['think_ms']} + voice {item['voice_ms']})")
    if felt_line:
        lines.append(felt_line)
    lines.append("")
    return lines


def _render_report_block(s: dict, score: float | None) -> str:
    from datetime import timezone

    rate = s["prices_used"]["usd_to_inr"] or 0.0
    u, c, t = s["usage_totals"], s["cost_by_provider"], s["total_cost"]
    llm_usd, stt_usd = _provider_sum(c, "llm_usd"), _provider_sum(c, "stt_usd")
    pp = s["prices_used"]
    tts_inr = c["sarvam"]["tts_inr"]
    llm_inr, stt_inr = llm_usd * rate, stt_usd * rate
    groq_usd, openai_usd = c["groq"]["total_usd"], c["openai"]["total_usd"]
    groq_inr, openai_inr = groq_usd * rate, openai_usd * rate
    groq_what = " + ".join(n for n, prov in (("LLM " + str(pp["llm_model"]), pp["llm_provider"]), ("STT " + str(pp["stt_model"]), pp["stt_provider"])) if prov == "groq") or "not used"
    total_inr = t["inr"]
    tokens_total = u["llm_prompt_tokens"] + u["llm_completion_tokens"]
    minutes = round((s["wall_clock_seconds"] or 0) / 60)
    score_text = f"{score:.1f}/10" if score is not None else "n/a"
    percent = f"{score * 10:.0f}%" if score is not None else "n/a"
    levels = ", ".join(f"L{n}" for n in (s["levels"] or [])) or "n/a"
    started = s["started_at"] or ""
    stamp = started[:19].replace("T", " ") if started else datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    domain = f"{s['role']} - {s['company']}"
    paise = total_inr * 100

    def pct(value_inr: float) -> str:
        return f"{(value_inr / total_inr * 100) if total_inr else 0.0:>4.1f}%"

    lines = [
        f"[{stamp}] [INTERVIEW] User: {s['candidate_profile_id']} | Session: {s['session_id']} | Domain: {domain} | "
        f"Level: {levels} | Duration: {minutes} min | Qs: {s['questions_asked']} (+{s['followups_asked']} follow-ups) | "
        f"Score: {score_text} | Tokens: {tokens_total:,} ({u['llm_prompt_tokens']:,}{_UP} {u['llm_completion_tokens']:,}{_DOWN}) | "
        f"{_stt_label()} x{u['stt_calls']} {u['stt_audio_seconds']:.0f}s ${stt_usd:.4f} | "
        f"Sarvam x{u['tts_calls']} {u['tts_chars']:,} chars {_RUPEE}{tts_inr:.2f} | "
        f"Cost: ${t['usd']:.4f} ({_RUPEE}{total_inr:.4f} / ~{paise:.1f}p) | Groq {_RUPEE}{groq_inr:.4f}",
        _RULE_HEAVY,
        "  AI INTERVIEW PLATFORM " + _DASH + " DETAILED TOKEN & COST REPORT",
        _RULE_HEAVY,
        f"  Generated    : {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')} UTC",
        f"  Session ID   : {s['session_id']}",
        f"  User         : {s['candidate_profile_id']}",
        f"  Domain       : {domain}",
        f"  Level        : {levels}",
        f"  Duration     : {minutes} min (planned {s['planned_duration_minutes']} min, ended by {s['ended_reason']})",
        f"  Questions    : {s['questions_asked']} asked ({s['answered']} answered), "
        f"{s['followups_asked']} follow-ups ({s.get('followups_answered', 0)} answered)",
        f"  Score        : {score_text}  ({percent})",
        "",
        _RULE_LIGHT,
        "  BREAKDOWN BY FEATURE",
        _RULE_LIGHT,
        f"  {'Feature':<34}{'Calls':>5}{'Prompt':>10}{'Output':>10}{'Cost (USD)':>14}{'Cost (INR)':>12}",
        "  " + _DOTS,
        f"  {'Answer Evaluation':<34}{u['llm_calls']:>5}{u['llm_prompt_tokens']:>10,}{u['llm_completion_tokens']:>10,}"
        f"{'$' + format(llm_usd, '.6f'):>14}{_RUPEE + format(llm_inr, '.4f'):>12}",
        f"  {'STT (' + _stt_label() + ')':<34}{u['stt_calls']:>5}{'':>20}{'$' + format(stt_usd, '.4f'):>14}"
        f"{_RUPEE + format(stt_inr, '.4f'):>12}  ({u['stt_audio_seconds'] / 60:.1f} min audio)",
        f"  {'TTS (Sarvam)':<34}{u['tts_calls']:>5}{'':>20}{'$' + format(c['sarvam']['tts_usd'], '.4f'):>14}"
        f"{_RUPEE + format(tts_inr, '.4f'):>12}  ({u['tts_chars']:,} characters)",
        "",
        _RULE_LIGHT,
        "  TOTAL SUMMARY",
        _RULE_LIGHT,
        f"  LLM calls total        : {u['llm_calls']}"
        + (f" ({u['llm_decision_calls']} quick follow-up decisions + {u['llm_background_calls']} background evaluations)"
           if u.get("llm_decision_calls") else ""),
        f"  STT                    : {_stt_label()} x{u['stt_calls']} ({u['stt_audio_seconds']:.1f}s audio)  ${stt_usd:.4f}  {_RUPEE}{stt_inr:.4f}",
        f"  TTS                    : Sarvam x{u['tts_calls']} ({u['tts_chars']:,} characters)  ${c['sarvam']['tts_usd']:.4f}  {_RUPEE}{tts_inr:.4f}",
        f"  Prompt tokens          : {u['llm_prompt_tokens']:,}",
        f"  Completion tokens      : {u['llm_completion_tokens']:,}",
        f"  Total tokens           : {tokens_total:,}",
        "",
        *_reply_latency_lines(s),
        "  COST BY FUNCTION",
        "  " + "─" * 50,
        f"  {'Answer Evaluation':<34} x{u['llm_calls']:<4}{_RUPEE}{llm_inr:<9.4f} ({pct(llm_inr)})  ~{llm_inr * 100:.2f}p",
        f"  {'STT (' + _stt_label() + ')':<34} x{u['stt_calls']:<4}{_RUPEE}{stt_inr:<9.4f} ({pct(stt_inr)})  ~{stt_inr * 100:.2f}p",
        f"  {'TTS (Sarvam)':<34} x{u['tts_calls']:<4}{_RUPEE}{tts_inr:<9.4f} ({pct(tts_inr)})  ~{tts_inr * 100:.2f}p",
        "  " + "─" * 50,
        f"  LLM COST (INR)         : {_RUPEE}{llm_inr:.4f}  ({pp['llm_provider']}: {pp['llm_model']})",
        f"  TTS COST (INR/Sarvam)  : {_RUPEE}{tts_inr:.4f}  ({u['tts_chars']:,} characters)",
        f"  STT COST (INR)         : {_RUPEE}{stt_inr:.4f}  ({u['stt_audio_seconds']:.1f}s audio, estimate; {pp['stt_provider']}: {pp['stt_model']})",
        "",
        "  COST BY PROVIDER",
        "  " + "─" * 50,
        f"  {'Groq (' + groq_what + ')':<34} {_RUPEE}{groq_inr:<9.4f} ({pct(groq_inr)})  ${groq_usd:.6f}",
        f"  {'Sarvam (TTS)':<34} {_RUPEE}{tts_inr:<9.4f} ({pct(tts_inr)})",
        f"  {'OpenAI':<34} {_RUPEE}{openai_inr:<9.4f} ({pct(openai_inr)})  ${openai_usd:.6f}",
        "  " + "─" * 50,
        f"  TOTAL COST (INR)       : {_RUPEE}{total_inr:.4f}  (~{paise:.1f} paise)",
        f"  TOTAL COST (USD)       : ${t['usd']:.4f}",
        f"  (approx {t['usd'] * 100:.6f} cents, USD to INR rate {rate})",
        "",
        _RULE_HEAVY,
        f"  END OF REPORT {_DASH} Session {s['session_id']}",
        _RULE_HEAVY,
        "",
    ]
    return "\n".join(lines) + "\n"


def _write_report_file(db, session, summary: dict) -> None:
    """Add this interview's block to logs/report.txt, or replace it when the interview was reported before."""
    try:
        sid = summary["session_id"]
        block = _render_report_block(summary, _overall_score(db, session))
        with _lock:
            path = report_file_path()
            text = path.read_text(encoding="utf-8") if path.exists() else ""
            start_marker = f"Session: {sid} |"
            end_marker = f"END OF REPORT {_DASH} Session {sid}"
            start = end = -1
            if start_marker in text and end_marker in text:
                start = text.rfind("\n", 0, text.index(start_marker)) + 1
                end_line = text.index(end_marker)
                end = text.find("\n", text.find("\n", end_line) + 1) + 1  # the end marker line and its closing rule
                if text[end:end + 1] == "\n":
                    end += 1  # the blank line after the block
            if start >= 0 and end > start:
                text = text[:start] + block + text[end:]
            else:
                text = text + block
            path.write_text(text, encoding="utf-8")
    except Exception:
        log.exception("Could not write logs/report.txt")


def finalize(db, session) -> None:
    """Write the interview's .json, .txt and the shared summary csv. Safe to call more than once."""
    try:
        summary = build_summary(db, session)
        base = interviews_dir() / f"interview_{session.id}"
        with _lock:
            Path(f"{base}.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
            Path(f"{base}.txt").write_text(_render_text(summary), encoding="utf-8")
            _update_csv(summary)
        _write_report_file(db, session, summary)
        log.info(
            "Interview %s finished: %s questions, %.1f s, cost $%.4f (Rs %.2f) | Groq Rs %.4f (LLM %s, STT %s) Sarvam Rs %.4f OpenAI Rs %.4f",
            session.id, summary["questions_asked"], summary["wall_clock_seconds"] or 0,
            summary["total_cost"]["usd"], summary["total_cost"]["inr"],
            _provider_inr(summary)["groq"], summary["prices_used"]["llm_model"], summary["prices_used"]["stt_model"],
            _provider_inr(summary)["sarvam"], _provider_inr(summary)["openai"],
        )
    except Exception:
        log.exception("Could not write the interview usage report")
        try:
            db.rollback()
        except Exception:
            pass

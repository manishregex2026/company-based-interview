"""Q1 speed + steadier speech-to-text socket + better hints / follow-ups / lost-marks labels.
Seen in a real run (18:00 interview): the first answer is the slowest (4.6 s: listen 2.15 + think 2.1), and two answers lost the WebSocket
("timed out during opening handshake") and fell back to the upload (+1.3 s each, Q5 became 5.5 s). The report also had a hint that pointed at
something the candidate had already said, follow-ups that asked to list again what was listed, "Correctness" lines that were really "missing" things,
and the wording "final capped at 6.8" where no cap applied (my mistake in apply_hint_short.py).
Changes:
1. realtime_stt.py: the socket is now OPENED WHEN THE QUESTION IS SENT (while the question is spoken and the candidate thinks), so the connect time
   (1.5-2.6 s, sometimes more) is gone from the first seconds of the answer, for every answer including Q1. If the connect is slow (2.5 s) a second
   attempt starts in parallel and the first one that connects wins (total limit 8 s). A pre-opened socket that died is replaced by a fresh one.
   New diagnostic in the log line of every answer: how long the commit took to be acknowledged and how long the transcript took after that, so the
   slow first answer can be traced to its cause instead of guessed.
2. live_interview.py: the hooks for that (pre-open after each question is sent, use it at stream_start, drop it at the end or when not needed).
   Same switches as before (STT_WS=on). Nothing is stored. If anything fails the old Opus / FLAC upload is used, as before.
3. evaluator_service.py, FAST_PROMPT: the hint must point at the MOST important thing the candidate did NOT say (never at something already said);
   a follow-up must not ask the candidate to list / name / explain again what they already said (ask why, what happens when it fails, a trade-off).
4. evaluator_service.py, _v2_lost_lines: a "Correctness" gap that only says something is missing (no wrong statement, not about the question itself) is
   shown under Coverage (or Depth when there is no coverage dimension). The marks are the same, only the label is honest.
5. report_service.py: the note says "capped" only when the cap (7.5) really decided the score.
Files: backend/services/realtime_stt.py, backend/routes/live_interview.py, backend/services/evaluator_service.py, backend/services/report_service.py
(backups .bak126 / .bak127 / .bak128 / .bak129). Needs apply_hint_short.py applied before. Idempotent, nothing changes on failure.
Run:  uv run python apply_q1_speed.py   then restart the server completely (Ctrl+C and start again)."""
import pathlib, shutil, sys

RT = pathlib.Path("backend/services/realtime_stt.py")
LV = pathlib.Path("backend/routes/live_interview.py")
EV = pathlib.Path("backend/services/evaluator_service.py")
RP = pathlib.Path("backend/services/report_service.py")
for p in (RT, LV, EV, RP):
    if not p.exists():
        sys.exit(f"ERROR: {p} not found. Run from the project root. Nothing was changed.")


def load(p):
    raw = p.read_bytes().decode("utf-8")
    return "\r\n" in raw, raw.replace("\r\n", "\n")


rtc, rt = load(RT)
lvc, lv = load(LV)
evc, ev = load(EV)
rpc, rp = load(RP)
done_rt = "_open_hedged" in rt
done_lv = "_prewarm_realtime" in lv
done_ev = "_gap_label" in ev
done_rp = "_HINT_CAP" in rp
if done_rt and done_lv and done_ev and done_rp:
    print("[skip] already applied.")
    sys.exit(0)
if "Follow-up effect:" not in rp and not done_rp:
    sys.exit("ERROR: apply_hint_short.py must be applied first. Nothing was changed.")
if "Please try again.\"" not in ev and not done_ev:
    sys.exit("ERROR: apply_hint_short.py must be applied first. Nothing was changed.")


def once(text, old, new, what):
    if text.count(old) != 1:
        sys.exit(f"ERROR: {what} was not found exactly once. Nothing was changed.")
    return text.replace(old, new, 1)


# ---------------------------------------------------------------- realtime_stt.py
if not done_rt:
    rt = once(rt, "CONNECT_TIMEOUT = 5.0\n",
              "CONNECT_TIMEOUT = 5.0\nHEDGE_AFTER = 2.5         # a connect that takes longer gets a second attempt in parallel\nOPEN_DEADLINE = 8.0       # the whole opening (both attempts) must be done by then\n",
              "CONNECT_TIMEOUT")
    helpers = '''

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
'''
    rt = once(rt, "\n\nclass RealtimeSTT:", helpers + "\n\nclass RealtimeSTT:", "class RealtimeSTT")
    rt = once(rt, 'def __init__(self, raw: bytearray, rate: int, model: str, api_key: str, hint: str = "", url: str = URL):\n',
              'def __init__(self, raw: bytearray, rate: int, model: str, api_key: str, hint: str = "", url: str = URL, prewarmed=None):\n',
              "the constructor")
    rt = once(rt, "        self._opened_at = time.perf_counter()\n",
              "        self._opened_at = time.perf_counter()\n        self._pre = prewarmed            # a socket opened when the question was sent (a Future), or None\n"
              "        self._commit_sent: float | None = None\n        self._commit_ack: float | None = None\n", "the constructor tail")
    old_connect = (
        "        try:\n"
        "            self._ws = await asyncio.wait_for(_open(self._url, {\"Authorization\": f\"Bearer {self._key}\"}), CONNECT_TIMEOUT + 1)\n"
        "            transcription = {\"model\": self._model, \"language\": \"en\"}\n"
        "            if self._hint:\n"
        "                transcription[\"prompt\"] = self._hint\n"
        "            await self._ws.send(json.dumps({\"type\": \"session.update\", \"session\": {\"type\": \"transcription\", \"audio\": {\"input\": {\n"
        "                \"format\": {\"type\": \"audio/pcm\", \"rate\": OUT_RATE}, \"transcription\": transcription, \"turn_detection\": None}}}}))\n"
        "            self._tasks.append(asyncio.ensure_future(self._reader()))\n"
        "            log.info(\"STT websocket: connected in %.0f ms\", (time.perf_counter() - self._opened_at) * 1000)\n"
    )
    new_connect = (
        "        try:\n"
        "            ws = None\n"
        "            if self._pre is not None:  # opened when the question was sent: normally ready long before the answer starts\n"
        "                try:\n"
        "                    ws = await asyncio.wait_for(asyncio.shield(self._pre), OPEN_DEADLINE)\n"
        "                    if not _is_open(ws):\n"
        "                        ws = None\n"
        "                except Exception:\n"
        "                    ws = None\n"
        "                if ws is not None:\n"
        "                    log.info(\"STT websocket: the pre-opened socket is used (waited %.0f ms)\", (time.perf_counter() - self._opened_at) * 1000)\n"
        "                else:\n"
        "                    log.info(\"STT websocket: the pre-opened socket was not usable, opening a new one\")\n"
        "            if ws is None:\n"
        "                ws = await open_session(self._url, self._key, self._model, self._hint)\n"
        "                log.info(\"STT websocket: connected in %.0f ms\", (time.perf_counter() - self._opened_at) * 1000)\n"
        "            self._ws = ws\n"
        "            self._tasks.append(asyncio.ensure_future(self._reader()))\n"
    )
    rt = once(rt, old_connect, new_connect, "the connect block")
    rt = once(rt, "                if kind == \"conversation.item.input_audio_transcription.completed\":\n",
              "                if kind == \"input_audio_buffer.committed\":\n                    self._commit_ack = time.perf_counter()\n"
              "                elif kind == \"conversation.item.input_audio_transcription.completed\":\n", "the reader events")
    rt = once(rt, "            await self._ws.send(json.dumps({\"type\": \"input_audio_buffer.commit\"}))\n",
              "            self._commit_sent = time.perf_counter()\n            await self._ws.send(json.dumps({\"type\": \"input_audio_buffer.commit\"}))\n", "the commit")
    old_log = (
        "            log.info(\"STT websocket: %.1f s of audio, %d KB sent while speaking, %d KB after Done, text %.0f ms after Done (%d words)\",\n"
        "                     self._sent_samples / OUT_RATE, self._sent_before_done // 1024,\n"
        "                     max(0, self._sent_samples * 2 - self._sent_before_done) // 1024, (time.perf_counter() - done_at) * 1000, len(text.split()))\n"
    )
    new_log = (
        "            now = time.perf_counter()\n"
        "            sent = self._commit_sent or now\n"
        "            ack = f\"{(self._commit_ack - sent) * 1000:.0f}\" if self._commit_ack else \"n/a\"\n"
        "            log.info(\"STT websocket: %.1f s of audio, %d KB sent while speaking, %d KB after Done, text %.0f ms after Done (%d words) \"\n"
        "                     \"[Done to commit %.0f ms, commit ack %s ms, transcript %.0f ms after the commit]\",\n"
        "                     self._sent_samples / OUT_RATE, self._sent_before_done // 1024,\n"
        "                     max(0, self._sent_samples * 2 - self._sent_before_done) // 1024, (now - done_at) * 1000, len(text.split()),\n"
        "                     (sent - done_at) * 1000, ack, (now - sent) * 1000)\n"
    )
    rt = once(rt, old_log, new_log, "the finish log")

# ---------------------------------------------------------------- live_interview.py
if not done_lv:
    old = (
        "        stream[\"rt\"] = RealtimeSTT(\n"
        "            stream[\"pcm\"], stream[\"rate\"], _setting(\"OPENAI_STT_MODEL\", \"gpt-4o-mini-transcribe\"), Settings().OPENAI_API_KEY,\n"
        "            hint=hint, url=os.getenv(\"STT_WS_URL\") or URL,\n"
        "        ).start()\n"
    )
    new = (
        "        pre = state.pop(\"rt_pre\", None)  # the socket opened when the question was sent\n"
        "        prewarmed = pre[\"fut\"] if pre and pre[\"hint\"] == hint else None\n"
        "        if pre and prewarmed is None:\n"
        "            asyncio.ensure_future(_discard_prewarm(pre[\"fut\"]))\n"
        "        stream[\"rt\"] = RealtimeSTT(\n"
        "            stream[\"pcm\"], stream[\"rate\"], _setting(\"OPENAI_STT_MODEL\", \"gpt-4o-mini-transcribe\"), Settings().OPENAI_API_KEY,\n"
        "            hint=hint, url=os.getenv(\"STT_WS_URL\") or URL, prewarmed=prewarmed,\n"
        "        ).start()\n"
    )
    lv = once(lv, old, new, "the RealtimeSTT creation")
    helpers = '''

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
'''
    lv = once(lv, "\n\ndef _sniff_audio(audio: bytes)", helpers + "\n\ndef _sniff_audio(audio: bytes)", "_sniff_audio")
    lv = once(lv, "    state[\"q_text\"] = result.question.text\n    state[\"tts_t0\"] = time.perf_counter()\n",
              "    state[\"q_text\"] = result.question.text\n    _prewarm_realtime(session, state)\n    state[\"tts_t0\"] = time.perf_counter()\n", "q_text line")
    lv = once(lv, "    elif kind == \"stream_cancel\":\n        await _close_realtime(state.pop(\"stream\", None))\n        state[\"listen\"] = None\n        return\n",
              "    elif kind == \"stream_cancel\":\n        await _close_realtime(state.pop(\"stream\", None))\n        state[\"listen\"] = None\n        _prewarm_realtime(session, state)\n        return\n",
              "the stream_cancel block")
    lv = once(lv, "        if not stream or len(stream[\"pcm\"]) < 3200:\n            await _close_realtime(stream)\n            state[\"listen\"] = None\n",
              "        if not stream or len(stream[\"pcm\"]) < 3200:\n            await _close_realtime(stream)\n            state[\"listen\"] = None\n            _prewarm_realtime(session, state)\n",
              "the no_speech block")
    lv = once(lv, "        if keep is not None:\n            keep.cancel()\n        await _close_realtime(state.get(\"stream\"))\n",
              "        if keep is not None:\n            keep.cancel()\n        await _close_realtime(state.get(\"stream\"))\n        await _drop_prewarm(state)\n", "the finally block")

# ---------------------------------------------------------------- evaluator_service.py
if not done_ev:
    ev = once(ev, "   Never reveal the answer, never repeat the question, never criticise.",
              "   Never reveal the answer, never repeat the question, never criticise.\n"
              "   The hint points at the MOST important thing the candidate did NOT say (a key point of the question that is absent). Never point at something the\n"
              "   candidate already said or listed (if they already named metrics, do not hint at metrics).", "the hint rule")
    ev = once(ev, "   Ask about ONE thing, at most 15 words, never repeat or rephrase the original question or an earlier question.",
              "   Ask about ONE thing, at most 15 words, never repeat or rephrase the original question or an earlier question.\n"
              "   Never ask the candidate to list, name or explain again something they already said or listed, and never ask \"explain in more detail\".\n"
              "   Ask WHY a choice was made, WHAT HAPPENS when it fails or in an edge case, or a TRADE-OFF.", "the follow-up rule")
    helper = (
        "_MISSING_GAP = re.compile(r\"\\b(missing|missed|lacks?|lacked|no (?:explanation|example|detail|mention)|more (?:detail|clarity|depth|specific)\\w*|\"\n"
        "                          r\"details? (?:on|of|about)|how to|not (?:explain|mention|cover|describe|specif)\\w*|did not|didn't|without)\\b\", re.I)\n"
        "_WRONG_GAP = re.compile(r\"\\b(wrong|incorrect|false|mistake|error|not true|untrue|inaccurate|confus\\w*|contradict\\w*|opposite)\\b|\\banswer(?:ed)?\\b|\\bquestion\\b\", re.I)\n\n\n"
        "def _gap_label(name: str, gap: str, dims: dict) -> str:\n"
        "    \"\"\"Name of the dimension a lost-marks line is shown under. A correctness gap that only says something is MISSING (no wrong statement, not about the\n"
        "    question itself) is shown under coverage, or depth when there is no coverage: correctness is only about wrong statements.\"\"\"\n"
        "    if name == \"correctness\" and gap and _MISSING_GAP.search(gap) and not _WRONG_GAP.search(gap):\n"
        "        return \"Coverage\" if \"coverage\" in dims else \"Depth\"\n"
        "    return name.capitalize()\n\n\n"
    )
    ev = once(ev, "def _merge_same_gaps(items: list) -> list:", helper + "def _merge_same_gaps(items: list) -> list:", "_merge_same_gaps")
    ev = once(ev, "            items.append([loss, name.capitalize() + \": \" + gap])\n",
              "            items.append([loss, _gap_label(name, gap, dims) + \": \" + gap])\n", "the lost-marks item")
    ev = once(ev, "                      (name.capitalize() + \": \" + gap) if gap else \"Small deductions across several areas, no single major gap.\"])",
              "                      (_gap_label(name, gap, dims) + \": \" + gap) if gap else \"Small deductions across several areas, no single major gap.\"])",
              "the fallback lost-marks item")

# ---------------------------------------------------------------- report_service.py
if not done_rp:
    old = (
        "        note = (f\"A hint was needed: first answer {first:g}, final capped at {q.score:g}.\" if hinted\n"
        "                else f\"Follow-up effect: first answer {first:g}, final {q.score:g}.\")\n"
    )
    new = (
        "        if hinted:  # \"capped\" only when the hint cap (HINT_MAX_SCORE in interview_engine.py) really decided the score\n"
        "            capped = abs(q.score - max(first, _HINT_CAP)) < 0.06\n"
        "            note = (f\"A hint was needed: first answer {first:g}, final capped at {q.score:g}.\" if capped\n"
        "                    else f\"A hint was needed: first answer {first:g}, final {q.score:g}.\")\n"
        "        else:\n"
        "            note = f\"Follow-up effect: first answer {first:g}, final {q.score:g}.\"\n"
    )
    rp = once(rp, old, new, "the note block")
    rp = once(rp, "def summarize(log: list[LogItem], planned: int) -> ReportBody:",
              "_HINT_CAP = 7.5  # keep equal to HINT_MAX_SCORE in interview_engine.py\n\n\ndef summarize(log: list[LogItem], planned: int) -> ReportBody:", "summarize")


def save(p, crlf, text, n):
    shutil.copy2(p, p.with_name(p.name + f".bak{n}"))
    p.write_bytes((text.replace("\n", "\r\n") if crlf else text).encode("utf-8"))


if not done_ev:
    save(EV, evc, ev, 126)
if not done_rp:
    save(RP, rpc, rp, 127)
if not done_rt:
    save(RT, rtc, rt, 128)
if not done_lv:
    save(LV, lvc, lv, 129)
print("Done. Restart the server completely. The speech socket now opens when the question is sent; check the log line 'STT websocket: the pre-opened socket is used'.")
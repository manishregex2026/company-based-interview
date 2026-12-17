// Live interview room: greeting -> "are you ready" -> question loop -> report.
import { h } from "../lib/dom.js";
import { api, wsUrl } from "../lib/api.js";
import { fmtClock } from "../lib/format.js";
import { confirmDialog, notify, spinner } from "../lib/ui.js";
import { renderReport } from "../shared/report-view.js";
import {
  media, getPlayError, getPlayDuration, micIsLive, openMic, stopStream, startPcmStream, playBlob, playStream, openVoiceStream, stopPlayback, describeMediaError, applySpeaker,
  loadFillers, playFiller, stopFiller,
} from "./devices.js";

const MIN_AUDIO_BYTES = 1500;
const MAX_RECONNECTS = 6;

// ---- timer (ring + digits). Colour state: ok -> warn (last quarter or 3 min) -> low (last 60 s)
function makeTimer(totalSeconds) {
  const digits = h("b", { class: "timer-digits" }, fmtClock(totalSeconds));
  const ring = h("span", { class: "timer-ring", "aria-hidden": "true" });
  const el = h("div", { class: "timer", role: "timer", "aria-label": "Time left" }, ring, digits);
  el.digits = digits;
  el.ring = ring;
  return el;
}

function paintTimer(el, left, total) {
  el.digits.textContent = fmtClock(left);
  const frac = total > 0 ? Math.max(0, Math.min(1, left / total)) : 0;
  el.ring.style.setProperty("--p", (frac * 100).toFixed(1) + "%");
  const warnAt = Math.max(61, Math.min(180, total * 0.25));
  el.classList.toggle("low", left <= 60);
  el.classList.toggle("warn", left > 60 && left <= warnAt);
}

export function renderRoom(root, { session, name, company, resumeStarted = false, onExit }) {
  const sid = session.session_id;
  const ui = {
    timer: makeTimer(session.duration_minutes * 60),
    counter: h("span", { class: "muted" }, ""),
    bar: h("i"),
    banner: h("div", { class: "banner hidden", role: "alert" }),
    avatar: h("div", { class: "avatar", "aria-hidden": "true" }, "AI"),
    label: h("div", { class: "q-label" }, "Interviewer"),
    text: h("div", { class: "q-big dim", "aria-live": "polite" }, "Connecting..."),
    note: h("div", { class: "muted small", style: { marginTop: ".4rem" } }),
    chip: h("span", { class: "state-chip" }, ""),
    level: h("div", { class: "meter hidden", "aria-hidden": "true" }, h("i")),
    transcript: h("div", { class: "transcript hidden" }),
    controls: h("div", { class: "controls" }),
    typebox: h("div", { class: "typebox hidden" }),
    you: h("div", { class: "you hidden" }),
    latency: h("div", { class: "card latency hidden", "aria-live": "off" }),
  };
  const levelBar = ui.level.firstChild;

  const endBtn = h("button", { class: "btn danger sm", type: "button" }, "End interview");
  root.replaceChildren(h("div", { class: "room" },
    h("div", { class: "room-top" },
      h("div", {}, h("b", {}, session.role), company ? h("span", { class: "muted" }, ` at ${company}`) : null, " ", ui.counter),
      h("div", { class: "row" }, ui.timer, endBtn)),
    h("div", { class: "progress", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": "100" }, ui.bar),
    ui.banner,
    h("div", { class: "card stage" },
      h("div", { class: "speaker-line" }, ui.avatar, h("div", { style: { flex: 1 } }, ui.label, ui.text, ui.note)),
      h("div", { class: "you", id: "you-block" }, ui.chip, ui.level, ui.transcript, ui.controls, ui.typebox)),
    ui.latency,
  ));
  ui.you = root.querySelector("#you-block");

  // ---- state
  let ws = null;
  let closed = false;
  let finished = false;
  let started = resumeStarted;
  let reconnects = 0;
  let pendingAudioFor = null;     // JSON message waiting for its audio frame
  let voiceStream = null;         // streamed voice that is arriving or playing
  let secondsLeft = null;
  let deadline = null;            // real clock time (ms) when the interview ends
  let warnedLow = false;
  let tick = null;
  let rec = null;                 // active recording handle
  let phase = "connecting";       // greeting | ready | question | listening | processing | done
  let lastAnswerText = "";
  let currentQuestion = null;
  let epoch = 0;                  // bumps whenever the flow moves on, so stale async work is dropped

  // ---- helpers
  const setChip = (text, recording = false) => {
    ui.chip.textContent = text;
    ui.chip.className = "state-chip" + (recording ? " rec" : "");
    ui.chip.classList.toggle("hidden", !text);
  };
  const showBanner = (msg) => {
    ui.banner.textContent = msg;
    ui.banner.classList.toggle("hidden", !msg);
  };
  const setControls = (...btns) => ui.controls.replaceChildren(...btns.filter(Boolean));
  const btn = (label, onclick, cls = "") => h("button", { class: "btn " + cls, type: "button", onclick }, label);
  const hideLevel = () => ui.level.classList.add("hidden");
  const send = (obj) => ws && ws.readyState === WebSocket.OPEN && ws.send(JSON.stringify(obj));

  function updateProgress(number) {
    ui.counter.textContent = `Question ${number}`;
    updateTimeBar();
  }

  function updateTimeBar() {
    if (secondsLeft == null) return;
    const totalSeconds = session.duration_minutes * 60;
    const pct = Math.max(0, Math.min(100, Math.round((1 - secondsLeft / totalSeconds) * 100)));
    ui.bar.style.width = pct + "%";
    ui.bar.parentElement.setAttribute("aria-valuenow", String(pct));
  }

  function setLeft(seconds) {
    secondsLeft = Math.max(0, Math.round(seconds));
    deadline = Date.now() + secondsLeft * 1000;
    paintTimer(ui.timer, secondsLeft, session.duration_minutes * 60);
    updateTimeBar();
  }

  function startTick() {
    clearInterval(tick);
    tick = setInterval(() => {
      if (deadline == null || finished) return;
      const left = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
      if (left === secondsLeft) return;
      secondsLeft = left;
      paintTimer(ui.timer, left, session.duration_minutes * 60);
      updateTimeBar();
      if (left === 60 && !warnedLow) {
        warnedLow = true;
        notify("1 minute left.", false);
      }
    }, 250);
  }

  function cancelRecording() {
    if (rec) {
      const r = rec;
      rec = null;
      r.discard = true;
      r.stop();
    }
    hideLevel();
  }

  // ---- latency card: how long the system took to reply after the candidate stopped speaking
  const latencyTurns = [];
  function showLatency(m) {
    latencyTurns.push(m);
    const sec = (ms) => `${(Math.max(0, ms) / 1000).toFixed(1)} s`;
    const avg = latencyTurns.reduce((n, t) => n + t.total_ms, 0) / latencyTurns.length;
    const tone = m.total_ms < 3000 ? "good" : m.total_ms < 5000 ? "warn" : "bad";
    const seg = (cls, ms) => h("i", { class: "lat-seg " + cls, style: { flex: String(Math.max(1, ms)) } });
    const key = (cls, label, ms) => h("span", {}, h("span", { class: "lat-dot " + cls }), label + " ", h("b", {}, sec(ms)));
    ui.latency.replaceChildren(
      h("div", { class: "lat-head" },
        h("b", {}, "Response speed"),
        h("span", { class: "lat-big" }, sec(m.total_ms)),
        h("span", { class: "badge " + tone }, tone === "good" ? "fast" : tone === "warn" ? "ok" : "slow"),
        h("span", { class: "muted small" }, `average ${sec(avg)} over ${latencyTurns.length} ${latencyTurns.length === 1 ? "reply" : "replies"}`)),
      h("div", { class: "lat-bar" }, seg("hear", m.hear_ms), seg("think", m.think_ms), seg("voice", m.voice_ms)),
      h("div", { class: "lat-legend" },
        key("hear", "Listening", m.hear_ms), key("think", "Thinking", m.think_ms), key("voice", "Voice", m.voice_ms)),
      h("div", { class: "lat-felt muted small" }, feltText));
    ui.latency.classList.remove("hidden");
  }

  // ---- FILLER_PHRASES: a short neutral line right after an answer ends, a "thinking" line only when the question is late,
  // and a measurement of what the candidate really heard (first sound after the answer ends, longest quiet gap).
  const FILLER_ON = new URLSearchParams(location.search).get("filler") !== "0"; // /app/?filler=0 turns the clips off in this browser
  const THINK_AFTER_MS = 2600; // after a follow-up answer the next question is quick: this practically never plays
  const THINK_AFTER_MAIN_MS = 1500; // after a main answer the reply takes 3 s or more: the thinking line follows the acknowledgement
  const API_BASE = ((window.APP_CONFIG && window.APP_CONFIG.API_BASE) || "").replace(/\/$/, "");
  let felt = null;
  let feltText = "";

  function feltStart() {
    feltAbort();
    felt = { t0: performance.now(), sounds: [], arrived: false, timer: null, filler: "", tries: 0 };
    const thinkAfter = currentQuestion && !currentQuestion.is_followup ? THINK_AFTER_MAIN_MS : THINK_AFTER_MS;
    if (FILLER_ON) {
      const ack = playFiller("ack");
      if (ack) {
        felt.sounds.push([felt.t0 + 30, felt.t0 + ack.ms]);
        felt.filler = "ack";
      }
      const thinkNow = () => {
        if (!felt || felt.arrived) return;
        const now = performance.now();
        const think = playFiller("think");
        if (think) {
          felt.sounds.push([now + 30, now + think.ms]);
          felt.filler = "ack+think";
        } else if (felt.tries++ < 4) {
          felt.timer = setTimeout(thinkNow, 200); // the acknowledgement is still playing: try again shortly
        }
      };
      felt.timer = setTimeout(thinkNow, thinkAfter);
    }
  }

  function feltArrived() { // the next line (question, closing) is on its way: no thinking clip any more
    if (!felt) return;
    felt.arrived = true;
    if (felt.timer) clearTimeout(felt.timer);
    felt.timer = null;
  }

  function feltAbort() {
    if (felt && felt.timer) clearTimeout(felt.timer);
    felt = null;
    stopFiller();
  }

  function feltDone() { // the next line has just started to play (or to show, when it has no voice)
    if (!felt) return;
    const done = felt;
    felt = null;
    if (done.timer) clearTimeout(done.timer);
    const end = performance.now();
    let cursor = done.t0;
    let longest = 0;
    let first = null;
    for (const [from, to] of done.sounds.sort((a, b) => a[0] - b[0])) {
      if (first === null) first = Math.max(0, from - done.t0);
      longest = Math.max(longest, from - cursor);
      cursor = Math.max(cursor, to);
    }
    longest = Math.max(longest, end - cursor);
    if (first === null) first = end - done.t0;
    const firstMs = Math.round(first);
    const longestMs = Math.round(longest);
    const sec = (ms) => `${(ms / 1000).toFixed(1)} s`;
    feltText = `Felt silence: first sound ${sec(firstMs)} after you stopped, longest quiet gap ${sec(longestMs)}` + (done.filler ? "" : " (no filler phrase)");
    const el = ui.latency.querySelector(".lat-felt");
    if (el) el.textContent = feltText;
    send({ type: "felt", first_sound_ms: firstMs, longest_quiet_ms: longestMs, filler: done.filler });
  }

  function speakingUi(on) {
    ui.avatar.classList.toggle("speaking", on);
  }

  // ---- speak (show text exactly when the sound starts)
  async function speak(text, blob, { label = "Interviewer", onDone } = {}) {
    const myEpoch = epoch;
    ui.label.textContent = label;
    ui.note.replaceChildren();
    ui.you.classList.add("hidden");
    ui.transcript.classList.add("hidden");
    setControls();
    if (!blob) {
      ui.text.textContent = text;
      ui.text.className = "q-big";
      feltDone();
      if (myEpoch === epoch && onDone) onDone();
      return;
    }
    ui.text.textContent = "";
    const shown = () => {
      if (myEpoch !== epoch) return;
      ui.text.textContent = text;
      ui.text.className = "q-big";
      speakingUi(true);
      feltDone();
    };
    const played = blob.isVoiceStream ? await playStream(blob, { onStart: shown }) : await playBlob(blob, { onStart: shown });
    speakingUi(false);
    if (myEpoch !== epoch) return;
    if (!played) {
      shown();
      const retry = h("button", { class: "btn sm primary", type: "button", onclick: async () => {
        const again = await playBlob(blob.isVoiceStream ? blob.toBlob() : blob, { onStart: () => speakingUi(true) });
        speakingUi(false);
        ui.note.textContent = again ? "Voice played." : `Voice still could not play (${getPlayError() || "unknown reason"}).`;
      } }, "Tap to play voice");
      ui.note.replaceChildren(`Voice could not play (${getPlayError() || "unknown reason"}). `, retry);
    } else {
      ui.note.textContent = `Voice played (${getPlayDuration().toFixed(1)} s).`;
    }
    if (onDone) onDone();
  }

  // silence after speech that submits the answer: 2500 ms by default (was 3000); /app/?silence=2000 (1200..6000) overrides it
  const SILENCE_SUBMIT_MS = (() => {
    const wanted = Number(new URLSearchParams(location.search).get("silence"));
    return wanted >= 1200 && wanted <= 6000 ? wanted : 2500;
  })();
  const MIN_SPOKEN_MS = 2000; // total voice needed before auto submit can happen
  const NOISE_GIVEUP_MS = 8000; // only a short noise heard, then quiet: treat as no speech

  // ---- listening
  function offerListen({ purpose, delay = 350 }) {
    const myEpoch = epoch;
    ui.you.classList.remove("hidden");
    setTimeout(() => {
      if (myEpoch === epoch && !finished) beginListening(purpose);
    }, delay);
  }

  async function beginListening(purpose) {
    cancelRecording();
    const myEpoch = epoch;
    if (!ws || ws.readyState !== WebSocket.OPEN) {
      showBanner("Not connected yet. Please wait a moment.");
      return fallbackControls(purpose);
    }
    try {
      await openMic(media.micId || undefined);
    } catch (e) {
      setChip("");
      showBanner(describeMediaError(e));
      return fallbackControls(purpose);
    }
    if (myEpoch !== epoch) {
      stopStream();
      return;
    }
    const myStream = media.stream;
    let capture = null;
    let finished = false;
    let heardSpeech = false;
    let speechStart = 0;
    let lastLoud = 0;
    let loudMs = 0;
    let lastTick = 0;
    const begin = Date.now();
    const handle = { discard: false, stop: () => finish("manual") };

    function finish(reason) {
      if (finished) return;
      finished = true;
      if (capture) capture.stop();
      hideLevel();
      if (media.stream === myStream) stopStream();
      rec = null;
      if (handle.discard || myEpoch !== epoch) {
        send({ type: "stream_cancel" });
        return;
      }
      if (!heardSpeech || reason === "no_speech") {
        send({ type: "stream_cancel" });
        if (purpose === "closing") {
          setChip("");
          setControls();
          send({ type: "closing_none" });
          return;
        }
        return noSpeech(purpose);
      }
      phase = "processing";
      setChip("Processing your voice...");
      setControls();
      send({ type: "stream_end" });
      if (purpose === "answer") feltStart();
    }

    const onLevel = (lvl) => {
      levelBar.style.width = Math.round(lvl * 100) + "%";
      const now = Date.now();
      const dt = lastTick ? Math.min(now - lastTick, 250) : 0;
      lastTick = now;
      if (lvl > 0.12) {
        if (!heardSpeech) speechStart = now;
        heardSpeech = true;
        lastLoud = now;
        loudMs += dt;
      }
      const spoken = loudMs >= (purpose === "answer" ? MIN_SPOKEN_MS : 600); // short "yes" must still work for ready / closing
      if (spoken && now - lastLoud > SILENCE_SUBMIT_MS) finish("silence");
      else if (heardSpeech && !spoken && now - lastLoud > NOISE_GIVEUP_MS) finish("no_speech");
      else if (!heardSpeech && now - begin > (purpose === "closing" ? 5000 : 15000)) finish("no_speech");
      else if (now - begin > 180000) finish("max");
    };

    rec = handle;
    phase = purpose === "ready" ? "ready" : "listening";
    showBanner("");
    ui.level.classList.remove("hidden");
    ui.transcript.classList.add("hidden");
    if (purpose === "closing") {
      setChip("Listening... ask your question now", true);
      setControls(btn("I have no question", () => {
        handle.discard = true;
        handle.stop();
        send({ type: "closing_none" });
      }, "primary"));
    } else {
      setChip(purpose === "ready" ? "Listening... say yes when you are ready" : "Listening... speak your answer", true);
      setControls(
        btn(purpose === "ready" ? "Stop" : "I'm done", () => handle.stop(), "primary"),
        purpose === "ready" ? btn("Yes, I'm ready", () => confirmReady()) : btn("Skip question", () => skipQuestion()),
        purpose === "answer" ? btn("Type instead", () => showTyping()) : null);
    }

    try {
      capture = await startPcmStream(myStream, {
        onChunk: (buf) => {
          if (!finished && ws && ws.readyState === WebSocket.OPEN) ws.send(buf);
        },
        onLevel,
      });
    } catch (e) {
      finished = true;
      rec = null;
      hideLevel();
      stopStream();
      setChip("");
      showBanner("Could not start the microphone stream (" + (e && e.message ? e.message : "unknown error") + "). You can type your answer.");
      return fallbackControls(purpose);
    }
    if (finished) {
      capture.stop();
      return;
    }
    send({ type: "stream_start", purpose, rate: capture.rate });
  }

  function noSpeech(purpose) {
    setChip("I did not hear anything.");
    fallbackControls(purpose);
  }

  function fallbackControls(purpose) {
    if (purpose === "closing") {
      setControls(btn("I have no question", () => send({ type: "closing_none" }), "primary"));
      return;
    }
    phase = purpose === "ready" ? "ready" : "listening";
    if (purpose === "ready") {
      setControls(btn("Yes, I'm ready", () => confirmReady(), "primary"), btn("Try speaking again", () => beginListening("ready")));
    } else {
      setControls(btn("Answer again", () => beginListening("answer"), "primary"), btn("Type instead", () => showTyping()), btn("Skip question", () => skipQuestion()));
    }
  }

  function showTyping() {
    cancelRecording();
    const box = h("textarea", { "aria-label": "Type your answer", maxlength: "5000", placeholder: "Type your answer here" });
    const submit = btn("Send answer", () => {
      const text = box.value.trim();
      if (!text) return notify("Type something first.", true);
      sendText(text);
    }, "primary");
    ui.typebox.replaceChildren(box, h("div", { class: "row" }, submit, btn("Cancel", () => {
      ui.typebox.classList.add("hidden");
      fallbackControls("answer");
    })));
    ui.typebox.classList.remove("hidden");
    setChip("");
    box.focus();
  }

  function sendText(text) {
    lastAnswerText = text;
    ui.typebox.classList.add("hidden");
    phase = "processing";
    setChip("Evaluating your answer...");
    setControls();
    ui.transcript.textContent = "You: " + text;
    ui.transcript.classList.remove("hidden");
    send({ type: "answer_text", text });
  }

  function confirmReady() {
    cancelRecording();
    epoch++;
    ui.typebox.classList.add("hidden");
    setChip("Starting...");
    setControls();
    send({ type: "start" });
  }

  function skipQuestion() {
    cancelRecording();
    ui.typebox.classList.add("hidden");
    phase = "processing";
    setChip("Skipping...");
    setControls();
    send({ type: "skip" });
  }

  // ---- incoming messages
  function onJson(msg) {
    if (msg.type === "question" || msg.type === "followup" || msg.type === "closing" || msg.type === "farewell") feltArrived();
    else if (msg.type === "error" || msg.type === "finished") feltAbort();
    switch (msg.type) {
      case "greeting":
      case "question":
      case "followup":
        if (msg.type !== "greeting") {
          started = true;
          currentQuestion = msg;
          updateProgress(msg.number);
        }
        if (msg.has_audio && msg.audio_stream) {
          voiceStream = openVoiceStream(msg.audio_stream.rate);
          present(msg, voiceStream);
        } else if (msg.has_audio) pendingAudioFor = msg;
        else present(msg, null);
        break;
      case "closing":
      case "farewell":
        if (msg.has_audio) pendingAudioFor = msg;
        else present(msg, null);
        break;
      case "ready_result":
        if (msg.ready) confirmReady();
        else {
          setChip("");
          ui.transcript.textContent = msg.text ? `You said: "${msg.text}"` : "";
          ui.transcript.classList.toggle("hidden", !msg.text);
          ui.text.textContent = "No problem. Say yes when you are ready, or press the button.";
          fallbackControls("ready");
          offerListen({ purpose: "ready", delay: 600 });
        }
        break;
      case "transcript":
        lastAnswerText = msg.text || "";
        if (msg.text) {
          ui.transcript.textContent = "You said: " + msg.text;
          ui.transcript.classList.remove("hidden");
          setChip("Evaluating your answer...");
        }
        break;
      case "audio_end":
        if (voiceStream) {
          voiceStream.end();
          voiceStream = null;
        }
        break;
      case "time":
        setLeft(msg.seconds_left);
        break;
      case "time_up":
        showBanner("Time is up. Finishing your interview...");
        break;
      case "latency":
        showLatency(msg);
        break;
      case "warning":
        if (msg.code === "tts_failed") showBanner(msg.message);
        break;
      case "error":
        onError(msg);
        break;
      case "finished":
        onFinished(msg.reason);
        break;
      default:
        break;
    }
  }

  function present(msg, blob) {
    if (msg.type === "closing" || msg.type === "farewell") return presentClosing(msg, blob);
    epoch++;
    cancelRecording();
    ui.typebox.classList.add("hidden");
    ui.transcript.classList.add("hidden");
    setChip("");
    showBanner("");
    const isGreeting = msg.type === "greeting";
    const levelTag = msg.level ? ` \u00b7 L${msg.level}` : "";
    const label = isGreeting ? "Interviewer" : (msg.is_followup ? `Question ${msg.number} (follow-up)` : `Question ${msg.number}`) + levelTag;
    phase = isGreeting ? "greeting" : "question";
    speak(msg.text, blob, {
      label,
      onDone: () => {
        phase = isGreeting ? "ready" : "listening";
        ui.you.classList.remove("hidden");
        if (isGreeting) {
          setControls(btn("Yes, I'm ready", () => confirmReady(), "primary"), btn("Replay", () => replay()));
        } else {
          setControls(btn("Replay question", () => replay()), btn("Skip question", () => skipQuestion()), btn("Type instead", () => showTyping()));
        }
        offerListen({ purpose: isGreeting ? "ready" : "answer" });
      },
    });
  }

  function presentClosing(msg, blob) {
    epoch++;
    cancelRecording();
    ui.typebox.classList.add("hidden");
    ui.transcript.classList.add("hidden");
    setChip("");
    showBanner("");
    endBtn.classList.add("hidden");
    const farewell = msg.type === "farewell";
    phase = farewell ? "done" : "closing";
    speak(msg.text, blob, {
      label: "Interviewer",
      onDone: () => {
        if (farewell) {
          setTimeout(() => onFinished("time_up"), blob ? 300 : 1800);
          return;
        }
        offerListen({ purpose: "closing" });
      },
    });
  }

  function replay() {
    cancelRecording();
    epoch++;
    setChip("");
    setControls();
    send(started ? { type: "repeat" } : { type: "greet", name });
  }

  function onError(msg) {
    const again = (purpose) => {
      setChip("");
      fallbackControls(purpose);
    };
    switch (msg.code) {
      case "no_speech":
        ui.transcript.classList.add("hidden");
        setChip("I could not hear an answer.");
        fallbackControls("answer");
        break;
      case "stt_failed":
        showBanner("Could not understand the audio. Try again or type your answer.");
        again(phase === "ready" ? "ready" : "answer");
        break;
      case "evaluation_failed":
        showBanner(msg.message);
        setChip("");
        setControls(
          lastAnswerText ? btn("Send again", () => sendText(lastAnswerText), "primary") : null,
          btn("Type instead", () => showTyping()),
          btn("Skip question", () => skipQuestion()));
        break;
      case "rate_limited":
        showBanner(msg.message);
        again("answer");
        break;
      default:
        showBanner(msg.message || "Something went wrong.");
        if (started && currentQuestion) fallbackControls("answer");
        else fallbackControls("ready");
    }
  }

  async function onFinished(reason) {
    if (finished) return;
    finished = true;
    epoch++;
    cancelRecording();
    stopPlayback();
    clearInterval(tick);
    closeSocket();
    stopStream();
    root.replaceChildren(h("div", { class: "wizard" }, h("div", { class: "card" }, spinner("Your interview is complete. Preparing your report..."))));
    let report = null;
    let lastError = null;
    for (let i = 0; i < 8 && !report; i++) {
      try {
        report = await api(`/interviews/${sid}/report`);
      } catch (e) {
        lastError = e;
        await new Promise((r) => setTimeout(r, 1200));
      }
    }
    onExit({ finished: true });
    if (!report) {
      root.replaceChildren(h("div", { class: "wizard" }, h("div", { class: "card" },
        h("h2", {}, "Interview complete"), h("p", { class: "err" }, "The report is not ready yet: " + (lastError ? lastError.message : "unknown error")),
        btn("Try again", () => location.reload(), "primary"))));
      return;
    }
    root.replaceChildren(h("div", { class: "wizard", style: { maxWidth: "900px" } },
      reason === "too_many_no_answers"
        ? h("div", { class: "banner", style: { marginBottom: "1rem" } }, "The interview was ended because three questions in a row were skipped or left without an answer.")
        : null,
      renderReport(report, {
        heading: "Your interview report",
        actions: [btn("Print or save as PDF", () => window.print()), btn("Start a new interview", () => onExit({ again: true }), "primary")],
      })));
    window.scrollTo(0, 0);
  }

  // ---- socket
  function closeSocket() {
    closed = true;
    if (ws) {
      ws.onclose = ws.onerror = ws.onmessage = null;
      try {
        ws.close();
      } catch (_) {
        /* already closed */
      }
    }
  }

  function connect() {
    if (closed) return;
    ws = new WebSocket(wsUrl(`/ws/interviews/${sid}`));
    ws.binaryType = "arraybuffer";
    ws.onopen = () => {
      reconnects = 0;
      showBanner("");
      send({ type: "hello", stream_audio: !!(window.AudioContext || window.webkitAudioContext) });
      if (started) {
        setChip("Resuming...");
        send({ type: "start" });
      } else {
        send({ type: "greet", name });
      }
    };
    ws.onmessage = (ev) => {
      if (typeof ev.data === "string") {
        try {
          onJson(JSON.parse(ev.data));
        } catch (_) {
          /* ignore malformed frames */
        }
        return;
      }
      if (voiceStream) {
        voiceStream.push(ev.data);
        return;
      }
      const msg = pendingAudioFor;
      pendingAudioFor = null;
      if (msg) present(msg, ev.data.byteLength ? new Blob([ev.data], { type: "audio/wav" }) : null);
    };
    ws.onclose = () => {
      if (closed || finished) return;
      cancelRecording();
      stopPlayback();
      feltAbort();
      voiceStream = null;
      if (reconnects >= MAX_RECONNECTS) {
        showBanner("Connection lost. Check your internet and reload this page to continue.");
        setControls(btn("Reconnect", () => {
          reconnects = 0;
          connect();
        }, "primary"));
        return;
      }
      reconnects++;
      epoch++;
      showBanner(`Connection lost. Reconnecting (${reconnects}/${MAX_RECONNECTS})...`);
      setTimeout(connect, Math.min(1000 * 2 ** (reconnects - 1), 8000));
    };
  }

  endBtn.addEventListener("click", async () => {
    const ok = await confirmDialog({
      title: "End the interview now?",
      message: "Your report will be created from the questions answered so far. This cannot be undone.",
      confirmLabel: "End interview", danger: true,
    });
    if (ok) {
      cancelRecording();
      stopPlayback();
      feltAbort();
      send({ type: "end" });
    }
  });

  applySpeaker(media.speakerId || undefined);
  if (FILLER_ON) loadFillers(API_BASE);
  startTick();
  connect();

  return () => {
    epoch++;
    cancelRecording();
    stopPlayback();
    feltAbort();
    clearInterval(tick);
    closeSocket();
  };
}

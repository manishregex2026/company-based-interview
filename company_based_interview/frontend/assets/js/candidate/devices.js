// Microphone, speaker, recording and playback helpers.
import { store } from "../lib/store.js";

export const media = { stream: null, micId: store.get("micId"), speakerId: store.get("speakerId") };

const MIME_CANDIDATES = ["audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus", "audio/mp4"];

export function pickMime() {
  if (typeof MediaRecorder === "undefined") return null;
  if (typeof MediaRecorder.isTypeSupported !== "function") return "";
  return MIME_CANDIDATES.find((m) => MediaRecorder.isTypeSupported(m)) ?? "";
}

export const supportsRecording = () => !!navigator.mediaDevices?.getUserMedia && pickMime() !== null;
export const supportsSpeakerChoice = () => typeof HTMLMediaElement !== "undefined" && "setSinkId" in HTMLMediaElement.prototype;

export function describeMediaError(err) {
  switch (err && err.name) {
    case "NotAllowedError":
    case "SecurityError":
      return "Microphone permission was blocked. Allow the microphone for this site in the browser address bar, then try again.";
    case "NotFoundError":
    case "OverconstrainedError":
      return "No microphone was found. Plug in a microphone or pick another one.";
    case "NotReadableError":
      return "The microphone is busy or unavailable. Close other apps that use it and try again.";
    default:
      return `Could not open the microphone (${(err && err.message) || "unknown error"}).`;
  }
}

export async function listDevices() {
  const all = await navigator.mediaDevices.enumerateDevices();
  const label = (d, i, kind) => d.label || `${kind} ${i + 1}`;
  return {
    mics: all.filter((d) => d.kind === "audioinput").map((d, i) => ({ id: d.deviceId, label: label(d, i, "Microphone") })),
    speakers: all.filter((d) => d.kind === "audiooutput").map((d, i) => ({ id: d.deviceId, label: label(d, i, "Speaker") })),
  };
}

export function stopStream() {
  if (media.stream) media.stream.getTracks().forEach((t) => t.stop());
  media.stream = null;
}

export async function openMic(deviceId) {
  stopStream();
  // Echo cancellation makes Windows treat the page as a call and lower all other sound, so it stays off.
  // /app/?rawmic=1 turns the browser noise suppression off (raw sound for speech-to-text), /app/?rawmic=0 turns it on again.
  let rawMic = false;
  try {
    const flag = new URLSearchParams(location.search).get("rawmic");
    if (flag === "1" || flag === "0") localStorage.setItem("rawmic", flag);
    rawMic = localStorage.getItem("rawmic") === "1";
  } catch (e) { /* storage not available: keep the default */ }
  const audio = { echoCancellation: false, noiseSuppression: !rawMic, autoGainControl: true };
  if (deviceId) audio.deviceId = { exact: deviceId };
  try {
    media.stream = await navigator.mediaDevices.getUserMedia({ audio });
  } catch (err) {
    if (deviceId && (err.name === "OverconstrainedError" || err.name === "NotFoundError")) {
      media.stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } else {
      throw err;
    }
  }
  const track = media.stream.getAudioTracks()[0];
  media.micId = (track && track.getSettings().deviceId) || deviceId || "";
  store.set("micId", media.micId);
  return media.stream;
}

export const micIsLive = () => !!media.stream && media.stream.getAudioTracks().some((t) => t.readyState === "live");

/** Calls onLevel(0..1) about 20 times per second. Returns a stop function. */
export function watchLevel(stream, onLevel) {
  const Ctx = window.AudioContext || window.webkitAudioContext;
  const ctx = new Ctx();
  const source = ctx.createMediaStreamSource(stream);
  const analyser = ctx.createAnalyser();
  analyser.fftSize = 1024;
  source.connect(analyser);
  const data = new Uint8Array(analyser.fftSize);
  const timer = setInterval(() => {
    analyser.getByteTimeDomainData(data);
    let peak = 0;
    for (const v of data) peak = Math.max(peak, Math.abs(v - 128));
    onLevel(Math.min(1, (peak / 128) * 2.2));
  }, 50);
  if (ctx.state === "suspended") ctx.resume().catch(() => {});
  return () => {
    clearInterval(timer);
    try {
      source.disconnect();
    } catch (_) {
      /* already disconnected */
    }
    ctx.close().catch(() => {});
  };
}

/** Records one answer. Stops on stop(), on silence after speech (auto), or after maxMs. Resolves with a Blob (or null when nothing was captured). */
export function recordAnswer(stream, { onLevel = () => {}, silenceMs = 2200, minSpeechMs = 600, maxMs = 180000, threshold = 0.12, noSpeechMs = 15000 } = {}) {
  const mime = pickMime();
  if (mime === null) throw new Error("This browser cannot record audio. Use Chrome, Edge, Firefox or Safari 14.1+.");
  if (!micIsLive()) throw new Error("The microphone is not available. Reconnect it and try again.");
  const recorder = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
  const chunks = [];
  let stopLevel = () => {};
  let finished = false;
  let reason = "manual";
  let resolveDone;
  const done = new Promise((res) => (resolveDone = res));

  recorder.ondataavailable = (e) => e.data && e.data.size && chunks.push(e.data);
  recorder.onerror = () => finish("error");
  recorder.onstop = () => {
    stopLevel();
    clearTimeout(maxTimer);
    const blob = chunks.length ? new Blob(chunks, { type: recorder.mimeType || mime || "audio/webm" }) : null;
    resolveDone({ blob, reason, heardSpeech });
  };

  let heardSpeech = false;
  let speechStart = 0;
  let lastLoud = 0;
  const begin = Date.now();
  const maxTimer = setTimeout(() => finish("max"), maxMs);

  function finish(why) {
    if (finished) return;
    finished = true;
    reason = why;
    if (recorder.state !== "inactive") recorder.stop();
  }

  stopLevel = watchLevel(stream, (lvl) => {
    onLevel(lvl);
    const now = Date.now();
    if (lvl > threshold) {
      if (!heardSpeech) speechStart = now;
      heardSpeech = true;
      lastLoud = now;
    }
    if (heardSpeech && now - speechStart > minSpeechMs && now - lastLoud > silenceMs) finish("silence");
    if (!heardSpeech && now - begin > noSpeechMs) finish("no_speech");
  });

  recorder.start(250);
  return { done, stop: () => finish("manual"), mime: recorder.mimeType };
}

// ---- playback -------------------------------------------------------------

const player = new Audio();
player.preload = "auto";
let currentUrl = null;
let lastPlayError = "";
export const getPlayError = () => lastPlayError;
let lastPlayDuration = 0;
export const getPlayDuration = () => lastPlayDuration;

export async function applySpeaker(deviceId) {
  media.speakerId = deviceId || "";
  store.set("speakerId", media.speakerId);
  if (supportsSpeakerChoice() && deviceId !== undefined) {
    try {
      let target = deviceId || "";
      if (target && navigator.mediaDevices && navigator.mediaDevices.enumerateDevices) {
        const all = await navigator.mediaDevices.enumerateDevices();
        const outputs = all.filter((d) => d.kind === "audiooutput");
        // a saved output that no longer exists would play into nothing: use the system default instead
        if (outputs.length && !outputs.some((d) => d.deviceId === target)) target = "";
      }
      await player.setSinkId(target);
      if (!target && deviceId) {
        media.speakerId = "";
        store.set("speakerId", "");
      }
    } catch (_) {
      try {
        await player.setSinkId("");
      } catch (__) {
        /* the default output stays */
      }
      media.speakerId = "";
      store.set("speakerId", "");
    }
  }
}

export function stopPlayback() {
  if (activeVoice) {
    activeVoice.stop();
    activeVoice = null;
  }
  player.pause();
  player.onended = player.onerror = player.onplaying = null;
  if (currentUrl) URL.revokeObjectURL(currentUrl);
  currentUrl = null;
}

/** Plays a Blob. onStart fires when sound actually starts. Resolves true when finished, false when it could not play. */
export function playBlob(blob, { onStart = () => {} } = {}) {
  stopPlayback();
  return new Promise((resolve) => {
    const audioBlob = blob.type ? blob : new Blob([blob], { type: "audio/wav" });
    currentUrl = URL.createObjectURL(audioBlob);
    player.muted = false;
    player.volume = 1;
    player.src = currentUrl;
    player.onplaying = () => {
      player.onplaying = null;
      lastPlayDuration = Number.isFinite(player.duration) ? player.duration : 0;
      onStart();
    };
    lastPlayError = "";
    player.onended = () => resolve(true);
    player.onerror = () => {
      lastPlayError = player.error ? `media error ${player.error.code} ${player.error.message || ""}`.trim() : "media error";
      resolve(false);
    };
    const go = () => player.play().catch((e) => {
      lastPlayError = `${e.name}: ${e.message}`;
      resolve(false);
    });
    const wait = fillerRemainingMs(); // FILLER_PHRASES: let a playing clip finish first
    const url = currentUrl;
    if (wait > 0) setTimeout(() => { if (currentUrl === url) go(); }, wait);
    else go();
  });
}

// ---- streamed voice: 16-bit PCM pieces are played as they arrive (the sound starts before the whole audio exists) ----
let outCtx = null;
let outSink = null;
let activeVoice = null;

function outputContext() {
  const Ctx = window.AudioContext || window.webkitAudioContext;
  if (!outCtx || outCtx.state === "closed") {
    outCtx = new Ctx();
    outSink = null;
  }
  if (outSink !== (media.speakerId || "") && typeof outCtx.setSinkId === "function") {
    outSink = media.speakerId || "";
    outCtx.setSinkId(outSink).catch(() => {});
  }
  return outCtx;
}

/** Starts a streamed voice. push(ArrayBuffer) for every piece, end() when the server is done, stopPlayback() stops it. */
export function openVoiceStream(rate) {
  stopPlayback();
  const ctx = outputContext();
  if (ctx.state === "suspended") ctx.resume().catch(() => {});
  const v = { isVoiceStream: true, rate, pieces: [], sources: new Set(), next: fillerEndsAt, /* FILLER_PHRASES: queue after a playing clip */ seconds: 0, started: false, ended: false, stopped: false, onStart: () => {} };
  v.done = new Promise((resolve) => { v.finish = resolve; });
  v.settle = () => {
    if (v.ended && v.sources.size === 0 && !v.stopped) {
      lastPlayDuration = v.seconds;
      v.finish(true);
    }
  };
  v.push = (ab) => {
    if (v.stopped || !ab || ab.byteLength < 2) return;
    if (ctx.state === "suspended") ctx.resume().catch(() => {}); // the browser may pause the output at any time: wake it
    const n = ab.byteLength >> 1;
    const ints = new Int16Array(ab, 0, n);
    v.pieces.push(ab);
    const buffer = ctx.createBuffer(1, n, v.rate);
    const channel = buffer.getChannelData(0);
    for (let i = 0; i < n; i++) channel[i] = ints[i] / 32768;
    const source = ctx.createBufferSource();
    source.buffer = buffer;
    source.connect(ctx.destination);
    const at = Math.max(ctx.currentTime + 0.04, v.next);
    source.start(at);
    v.next = at + buffer.duration;
    v.seconds += buffer.duration;
    v.sources.add(source);
    source.onended = () => {
      v.sources.delete(source);
      v.settle();
    };
    if (!v.started) {
      v.started = true;
      setTimeout(() => { if (!v.stopped) v.onStart(); }, Math.max(0, (at - ctx.currentTime) * 1000));
      setTimeout(() => { // the browser may keep the audio output blocked: give up (after 3 s: a Bluetooth speaker may need a moment) and let the Tap-to-play button take over
        if (!v.stopped && ctx.state !== "running") {
          lastPlayError = "the browser blocked the audio output";
          v.stop();
          v.finish(false);
        }
      }, 3000);
    }
  };
  v.end = () => {
    v.ended = true;
    v.settle();
  };
  v.stop = () => {
    v.stopped = true;
    v.sources.forEach((s) => {
      s.onended = null;
      try { s.stop(); } catch (_) { /* already stopped */ }
    });
    v.sources.clear();
  };
  v.toBlob = () => {
    const bytes = v.pieces.reduce((n, p) => n + p.byteLength, 0);
    const buf = new ArrayBuffer(44 + bytes);
    const dv = new DataView(buf);
    const w = (o, s) => [...s].forEach((c, i) => dv.setUint8(o + i, c.charCodeAt(0)));
    w(0, "RIFF"); dv.setUint32(4, 36 + bytes, true); w(8, "WAVEfmt ");
    dv.setUint32(16, 16, true); dv.setUint16(20, 1, true); dv.setUint16(22, 1, true);
    dv.setUint32(24, v.rate, true); dv.setUint32(28, v.rate * 2, true); dv.setUint16(32, 2, true); dv.setUint16(34, 16, true);
    w(36, "data"); dv.setUint32(40, bytes, true);
    let at = 44;
    for (const p of v.pieces) {
      new Uint8Array(buf, at, p.byteLength).set(new Uint8Array(p));
      at += p.byteLength;
    }
    return new Blob([buf], { type: "audio/wav" });
  };
  activeVoice = v;
  return v;
}

/** Resolves true when the streamed voice finished, false when it could not play. onStart fires when sound starts. */
export function playStream(v, { onStart = () => {} } = {}) {
  lastPlayError = "";
  v.onStart = onStart;
  if (v.started) onStart();
  return v.done;
}

// ---- filler phrases (FILLER_PHRASES): short neutral clips played right after an answer ends, while the next question is prepared ----
const fillers = { ack: [], think: [] }; // decoded AudioBuffers, kept in memory only
let fillerLoading = null;
let fillerEndsAt = 0; // audio-clock time at which the clip that is playing now ends
let fillerNode = null;
const fillerLast = {};

/** Fetches and decodes the clips once. base = API base url ("" = same origin). Never throws; without clips nothing is played. */
export function loadFillers(base = "") {
  if (fillerLoading) return fillerLoading;
  fillerLoading = (async () => {
    try {
      for (let attempt = 0; attempt < 6; attempt++) {
        const res = await fetch(`${base}/interview-voice/fillers`, { cache: "no-store" });
        if (!res.ok) return;
        const info = await res.json();
        if (!info.enabled) return;
        if (info.ready && info.phrases && info.phrases.length) {
          const ctx = outputContext();
          for (const p of info.phrases) {
            try {
              const r = await fetch(`${base}/interview-voice/fillers/${p.id}.wav`, { cache: "no-store" });
              if (!r.ok) continue;
              const buffer = await ctx.decodeAudioData(await r.arrayBuffer());
              (fillers[p.kind] || (fillers[p.kind] = [])).push(buffer);
            } catch (_) { /* this clip is skipped */ }
          }
          return;
        }
        await new Promise((resolve) => setTimeout(resolve, 2500)); // the server is still making the clips
      }
    } catch (_) { /* no clips: the interview works exactly as before */ }
  })();
  return fillerLoading;
}

/** Plays one clip of kind "ack" or "think" now. Returns {ms} (clip length) or null when nothing was played. */
export function playFiller(kind) {
  const list = fillers[kind];
  if (!list || !list.length || !outCtx) return null;
  const ctx = outCtx;
  if (ctx.state !== "running") {
    ctx.resume().catch(() => {});
    return null; // never schedule a clip on a paused clock: it would play late
  }
  if (fillerEndsAt > ctx.currentTime) return null; // one is still playing
  let i = Math.floor(Math.random() * list.length);
  if (list.length > 1 && i === fillerLast[kind]) i = (i + 1) % list.length; // never the same line twice in a row
  fillerLast[kind] = i;
  const source = ctx.createBufferSource();
  source.buffer = list[i];
  source.connect(ctx.destination);
  const at = ctx.currentTime + 0.03;
  source.start(at);
  fillerEndsAt = at + list[i].duration;
  fillerNode = source;
  source.onended = () => { if (fillerNode === source) fillerNode = null; };
  return { ms: Math.round(list[i].duration * 1000) + 30 };
}

export function stopFiller() {
  if (fillerNode) {
    fillerNode.onended = null;
    try { fillerNode.stop(); } catch (_) { /* already stopped */ }
    fillerNode = null;
  }
  fillerEndsAt = 0;
}

function fillerRemainingMs() {
  return outCtx ? Math.max(0, (fillerEndsAt - outCtx.currentTime) * 1000) : 0;
}

/** A short WAV tone built in JS so no audio file is needed. */
export function makeBeep({ freq = 660, seconds = 0.9, rate = 22050 } = {}) {
  const n = Math.floor(rate * seconds);
  const buf = new ArrayBuffer(44 + n * 2);
  const v = new DataView(buf);
  const w = (o, s) => [...s].forEach((c, i) => v.setUint8(o + i, c.charCodeAt(0)));
  w(0, "RIFF"); v.setUint32(4, 36 + n * 2, true); w(8, "WAVEfmt ");
  v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
  v.setUint32(24, rate, true); v.setUint32(28, rate * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true);
  w(36, "data"); v.setUint32(40, n * 2, true);
  for (let i = 0; i < n; i++) {
    const env = Math.min(1, i / 800, (n - i) / 2000);
    const tone = Math.sin((2 * Math.PI * freq * i) / rate) + 0.5 * Math.sin((2 * Math.PI * freq * 1.5 * i) / rate);
    v.setInt16(44 + i * 2, Math.round(tone * env * 0.45 * 32767), true);
  }
  return new Blob([buf], { type: "audio/wav" });
}

// ---- speech recognition (the browser turns speech into text, no audio is uploaded) ----

export const supportsSpeech = () => !!(window.SpeechRecognition || window.webkitSpeechRecognition);

const YES_WORDS = new Set(["yes", "yeah", "yep", "yup", "sure", "ready", "okay", "ok", "absolutely", "definitely", "begin", "start", "go", "proceed", "correct", "right"]);
const NO_WORDS = new Set(["no", "nope", "not", "wait", "later", "hold", "dont", "don't", "never", "cant", "can't"]);

/** True when the text is a clear yes and has no negative word. */
export function isReadyText(text) {
  const words = (String(text || "").toLowerCase().match(/[a-z']+/g)) || [];
  return words.some((w) => YES_WORDS.has(w)) && !words.some((w) => NO_WORDS.has(w));
}

/** Wraps SpeechRecognition. onResult(finalText, interimText) fires while the candidate speaks. */
export function createRecognizer({ onResult, onError, onEnd, lang = "en-IN" }) {
  const Rec = window.SpeechRecognition || window.webkitSpeechRecognition;
  const r = new Rec();
  r.lang = lang;
  r.continuous = true;
  r.interimResults = true;
  r.maxAlternatives = 1;
  let finals = "";
  let interim = "";
  r.onresult = (e) => {
    interim = "";
    for (let i = e.resultIndex; i < e.results.length; i++) {
      const res = e.results[i];
      if (res.isFinal) finals += res[0].transcript + " ";
      else interim += res[0].transcript;
    }
    onResult(finals.trim(), interim.trim());
  };
  r.onerror = (e) => onError(e.error);
  r.onend = () => onEnd((finals + " " + interim).trim());
  return { start: () => r.start(), stop: () => r.stop(), abort: () => r.abort() };
}

// ---- live microphone streaming (16-bit PCM chunks, nothing is recorded to a file) ----

export const supportsPcm = () =>
  !!navigator.mediaDevices?.getUserMedia && !!(window.AudioContext || window.webkitAudioContext) && typeof AudioWorkletNode !== "undefined";

/** Calls onChunk(ArrayBuffer) about every 100 ms and onLevel(0..1) for every block. Resolves to { rate, stop }. */
export async function startPcmStream(stream, { onChunk, onLevel = () => {} }) {
  const Ctx = window.AudioContext || window.webkitAudioContext;
  let ctx;
  try {
    ctx = new Ctx({ sampleRate: 16000 });
  } catch (_) {
    ctx = new Ctx();
  }
  await ctx.audioWorklet.addModule(new URL("./pcm-worklet.js", import.meta.url));
  const source = ctx.createMediaStreamSource(stream);
  const node = new AudioWorkletNode(ctx, "pcm-capture");
  const silent = ctx.createGain();
  silent.gain.value = 0;
  source.connect(node);
  node.connect(silent);
  silent.connect(ctx.destination);
  let pending = [];
  let pendingBytes = 0;
  const flush = () => {
    if (!pendingBytes) return;
    const merged = new Uint8Array(pendingBytes);
    let at = 0;
    for (const part of pending) {
      merged.set(new Uint8Array(part), at);
      at += part.byteLength;
    }
    pending = [];
    pendingBytes = 0;
    onChunk(merged.buffer);
  };
  const threshold = Math.round(ctx.sampleRate * 0.1) * 2;
  let stopped = false;
  node.port.onmessage = (e) => {
    if (stopped) return;
    pending.push(e.data.pcm);
    pendingBytes += e.data.pcm.byteLength;
    onLevel(Math.min(1, e.data.peak * 2.2));
    if (pendingBytes >= threshold) flush();
  };
  if (ctx.state === "suspended") ctx.resume().catch(() => {});
  return {
    rate: ctx.sampleRate,
    stop: () => {
      if (stopped) return;
      flush();
      stopped = true;
      try {
        source.disconnect();
        node.disconnect();
      } catch (_) {
        /* already disconnected */
      }
      ctx.close().catch(() => {});
    },
  };
}

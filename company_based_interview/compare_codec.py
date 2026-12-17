"""Checks, on YOUR voice, that Opus upload gives the same words as FLAC (measure only: changes nothing in the project, keeps no audio).
For every recording it sends the SAME audio to OpenAI gpt-4o-mini-transcribe as  FLAC (what you use today)  and as  Opus 16 / 24 / 32 kbps,
then prints bytes, the API seconds, WER and how many technical words came out right. About Rs 1 of API use for 3 recordings.
Needs:  uv add av   (the same package the patch needs).  Keys are read from .env like the project does.
Run (no recordings needed):  uv add sounddevice   then   uv run python compare_codec.py --record 3
       It shows a paragraph, you press Enter, read it the way you speak in an interview, press Enter again. Saved as rec_1.wav + rec_1.txt (the words you were given).
Run (own files):   uv run python compare_codec.py sample_1.m4a sample_2.m4a sample_3.m4a      (wav / mp3 / m4a / webm all work, under 60 s each)
       Best: record 3-4 real interview-style answers (30-60 s, your normal mic, speak the way you do in the interview, with technical words).
       If a .txt with the exact words you said sits next to a recording (same name), WER is measured against it; otherwise against the FLAC transcript.
Option: --terms "YOLO,mAP,FAISS"   --upload-kbs 50 (your measured upload speed in KB/s, only for the estimate column)
DECISION RULE: switch STT_CODEC=opus on only if Opus WER is the same as FLAC (difference <= 1 point) and the technical-word count is not lower, on every file."""
import argparse, io, os, pathlib, re, sys, time

import httpx

URL = os.environ.get("STT_TEST_OPENAI_URL", "https://api.openai.com/v1/audio/transcriptions")
TERMS = ["YOLO", "mAP", "int8", "quantization", "TensorRT", "AUC-PR", "Isolation Forest", "autoencoder", "FAISS", "cross-encoder", "MRR",
         "embeddings", "precision", "recall"]


def words(t):
    return re.sub(r"[^a-z0-9' ]+", " ", (t or "").lower().replace("-", " ")).split()


def wer(ref, hyp):
    r, h = words(ref), words(hyp)
    if not r:
        return 0.0
    prev = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        cur = [i] + [0] * len(h)
        for j in range(1, len(h) + 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (r[i - 1] != h[j - 1]))
        prev = cur
    return 100.0 * prev[-1] / len(r)


def terms_ok(text, terms):
    flat = " ".join(words(text))
    return sum(1 for t in terms if " ".join(words(t)) in flat)


def key():
    v = os.environ.get("OPENAI_API_KEY", "")
    if not v:
        try:
            from backend.core.config import Settings
            v = Settings().OPENAI_API_KEY or ""
        except Exception:
            v = ""
    return v


def load_16k(path):
    import av, numpy as np
    c = av.open(str(path)); r = av.AudioResampler(format="s16", layout="mono", rate=16000); parts = []
    for fr in c.decode(audio=0):
        for g in r.resample(fr):
            parts.append(g.to_ndarray().reshape(-1))
    for g in r.resample(None):
        parts.append(g.to_ndarray().reshape(-1))
    c.close()
    return np.concatenate(parts).astype("int16")


def to_flac(x):
    import soundfile as sf
    b = io.BytesIO(); sf.write(b, x, 16000, format="FLAC", subtype="PCM_16"); return b.getvalue()


def to_opus(x, kbps, complexity=5):
    import av
    out = io.BytesIO(); c = av.open(out, "w", format="ogg"); s = c.add_stream("libopus", rate=16000)
    ctx = getattr(s, "cctx", s); ctx.bit_rate = kbps * 1000
    try:
        ctx.options = {"compression_level": str(complexity)}
    except Exception:
        pass
    try:
        ctx.layout = "mono"
    except Exception:
        pass
    f = av.AudioFrame.from_ndarray(x.reshape(1, -1), format="s16", layout="mono"); f.sample_rate = 16000
    for p in s.encode(f):
        c.mux(p)
    for p in s.encode(None):
        c.mux(p)
    c.close()
    return out.getvalue()


def call(client, name, mime, data):
    t = time.perf_counter()
    r = client.post(URL, headers={"Authorization": "Bearer " + key()},
                    data={"model": "gpt-4o-mini-transcribe", "language": "en", "temperature": "0"}, files={"file": (name, data, mime)})
    r.raise_for_status()
    return (r.json().get("text") or "").strip(), time.perf_counter() - t


PARAGRAPHS = [
    "I would use YOLO for real-time defect detection on the edge device. After training, I would apply int8 quantization and validate with "
    "precision, recall and mAP at point five, to make sure the accuracy does not drop. The latency budget is thirty milliseconds, so I would "
    "also test TensorRT on the device. If the false alarms are too high, I would tune the confidence threshold and add more hard negative images.",
    "Since failures are rare, I would not rely on accuracy. I would use AUC-PR, precision and recall, and a time-based split to avoid data leakage. "
    "An Isolation Forest is faster and simpler, while an autoencoder can capture complex nonlinear patterns but needs more training data. "
    "I would also set the alert threshold with the maintenance team, because a missed failure costs far more than a false alarm.",
    "For retrieval I would split the manuals into chunks, create embeddings and store them in a FAISS index. A cross-encoder re-ranker would then "
    "sort the top twenty chunks, and I would measure recall at k and MRR to evaluate the retrieval step. For the answer, I would ask the model "
    "to quote the source page, so the engineer can verify it.",
]


def record(n):
    """--record: read the paragraphs aloud, with your real mic. Returns the saved wav paths (each with a .txt of the given words)."""
    import threading
    import numpy as np
    import soundfile as sf
    try:
        import sounddevice as sd
    except Exception:
        sys.exit("Recording needs:  uv add sounddevice   (then run the same command again).")
    paths = []
    for i in range(1, n + 1):
        text = PARAGRAPHS[(i - 1) % len(PARAGRAPHS)]
        print(f"\n--- Recording {i} of {n}. Read this aloud the way you speak in an interview ---\n\n{text}\n")
        input("Press Enter, start reading; press Enter again when you finish... ")
        frames = []
        stream = sd.InputStream(samplerate=16000, channels=1, dtype="int16", callback=lambda d, f, t, s: frames.append(d.copy()))
        stream.start()
        input("(recording...) ")
        stream.stop(); stream.close()
        if not frames:
            sys.exit("No audio was captured. Check the microphone and try again.")
        x = np.concatenate(frames).reshape(-1)
        path = pathlib.Path(f"rec_{i}.wav")
        sf.write(str(path), x, 16000, subtype="PCM_16")
        path.with_suffix(".txt").write_text(text, encoding="utf-8")
        print(f"saved {path} ({len(x) / 16000:.1f} s)")
        paths.append(str(path))
    return paths


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="*")
    ap.add_argument("--record", type=int, default=0, metavar="N", help="record N paragraphs with your mic instead of giving files")
    ap.add_argument("--terms", default="")
    ap.add_argument("--upload-kbs", type=float, default=50.0)
    ap.add_argument("--complexity", type=int, default=5, help="Opus encoder effort 0-10 (the server default is 5)")
    ap.add_argument("--runs", type=int, default=2, help="send every format this many times (shows the normal run-to-run noise)")
    a = ap.parse_args()
    if a.record:
        a.files = record(max(1, min(6, a.record)))
    if not a.files:
        sys.exit("Give recordings, or use:  uv run python compare_codec.py --record 3")
    if not key():
        sys.exit("OPENAI_API_KEY not found (.env). Nothing was sent.")
    terms = [t.strip() for t in a.terms.split(",") if t.strip()] or TERMS
    bad = failed = good = 0
    summary = {}
    try:  # same certificate store as the project (Windows), so the API call is not refused
        import ssl
        import truststore
        verify = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:
        verify = True
    with httpx.Client(timeout=60.0, verify=verify) as client:
        for f in a.files:
            p = pathlib.Path(f)
            x = load_16k(p)
            ref_file = p.with_suffix(".txt")
            ref = ref_file.read_text(encoding="utf-8") if ref_file.exists() else None
            print(f"\n== {p.name}  ({len(x) / 16000:.1f} s)  reference: {'your .txt' if ref else 'the FLAC transcript'}")
            print(f"{'format':12} {'KB':>6} {'est.upload s':>12} {'API s':>6} {'WER %':>6} {'terms':>8}")
            variants = []
            for rep in range(a.runs):
                variants.append(("FLAC", "answer.flac", "audio/flac", to_flac(x)))
                for k in (24, 32):
                    variants.append((f"Opus {k}k", "answer.ogg", "audio/ogg", to_opus(x, k, a.complexity)))
            base_text, base_wer, base_terms = None, None, None
            for label, name, mime, data in variants:
                try:
                    text, secs = call(client, name, mime, data)
                except Exception as exc:
                    failed += 1
                    print(f"{label:12} failed: {exc}"); continue
                if label == "Opus 24k":
                    good += 1
                if base_text is None:
                    base_text = text
                w = wer(ref if ref else base_text, text)
                tt = terms_ok(text, terms)
                if base_wer is None:
                    base_wer, base_terms = w, tt
                flag = ""
                summary.setdefault(label, []).append((w, tt, len(data) / 1024, secs))
                print(f"{label:12} {len(data) / 1024:6.0f} {len(data) / 1024 / a.upload_kbs:12.1f} {secs:6.2f} {w:6.1f} {tt:4d}/{len(terms)}{flag}")
                if label != "FLAC" and text != base_text:
                    print(f"             differs from FLAC: {text[:160]}")
    if failed:
        sys.exit(f"\nRESULT: {failed} call(s) failed, so there is NO result. Fix the error above and run again (no need to --record again: use rec_1.wav rec_2.wav rec_3.wav).")
    print("\nAVERAGE over all files and runs:")
    print(f"{'format':12} {'KB':>6} {'API s':>6} {'WER %':>6} {'terms':>6}")
    avg = {}
    for label, rows in summary.items():
        n = len(rows)
        avg[label] = tuple(sum(r[i] for r in rows) / n for i in range(4))
        w, tt, kb, secs = avg[label]
        print(f"{label:12} {kb:6.0f} {secs:6.2f} {w:6.1f} {tt:6.1f}")
    f, o = avg.get("FLAC"), avg.get("Opus 24k")
    if not f or not o:
        sys.exit("\nRESULT: not enough results.")
    ok = (o[0] - f[0] <= 1.0) and (o[1] >= f[1] - 0.5)
    print("\nRESULT:", f"Opus 24k vs FLAC: WER {o[0]:.1f} vs {f[0]:.1f}, terms {o[1]:.1f} vs {f[1]:.1f}.",
          "Same quality -> safe to set STT_CODEC=opus." if ok else "Opus 24k is worse -> keep FLAC (or look at Opus 32k above).")
    print("Note: a different transcript between two runs of the SAME format is normal noise; compare the averages, not single rows.")


if __name__ == "__main__":
    main()
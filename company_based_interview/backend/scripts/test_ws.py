"""End-to-end voice test over WebSocket.

The test speaks its own answers with TTS, so no microphone is needed.
Usage:  uv run python -m backend.scripts.test_ws <session_id> [--voice-answers 2] [--base ws://127.0.0.1:8000]
"""
import argparse
import json

from websockets.sync.client import connect

from backend.services.voice_service import synthesize_speech

ANSWER = "I would first clarify the requirements, then design the data model and explain the trade-offs I considered."


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("session_id")
    parser.add_argument("--base", default="ws://127.0.0.1:8000")
    parser.add_argument("--voice-answers", type=int, default=2, help="how many answers to speak, the rest are skipped")
    args = parser.parse_args()

    seen = {"questions": 0, "audio": 0, "transcripts": 0}
    voice_left = args.voice_answers
    finished = False

    with connect(f"{args.base}/ws/interviews/{args.session_id}", max_size=20 * 1024 * 1024) as ws:
        ws.send(json.dumps({"type": "start"}))
        for _ in range(80):
            raw = ws.recv(timeout=120)
            assert isinstance(raw, str), "Unexpected binary frame"
            event = json.loads(raw)
            kind = event["type"]

            if kind in ("question", "followup"):
                seen["questions"] += 1
                print(f"{kind.upper()} {event['number']}/{event['total']}: {event['text']}")
                if event["has_audio"]:
                    audio = ws.recv(timeout=60)
                    assert isinstance(audio, bytes), "Expected question audio after the question message"
                    seen["audio"] += 1
                if voice_left > 0:
                    voice_left -= 1
                    ws.send(synthesize_speech(ANSWER))
                else:
                    ws.send(json.dumps({"type": "skip"}))
            elif kind == "transcript":
                seen["transcripts"] += 1
                print(f"   transcript: {event['text']!r}")
            elif kind == "evaluation":
                print(f"   score: {event['score']}  followup_asked: {event['followup_asked']}")
            elif kind == "warning":
                print(f"   warning: {event['message']}")
            elif kind == "error":
                raise AssertionError(f"Server error: {event['code']} - {event['message']}")
            elif kind == "finished":
                print(f"FINISHED (status: {event['status']})")
                finished = True
                break

    assert finished, "Interview did not finish"
    assert seen["questions"] >= 1, "No question received"
    assert seen["audio"] >= 1, "No question audio received"
    assert seen["transcripts"] >= 1 or args.voice_answers == 0, "No transcript received"
    print(f"\nSummary: {seen}")
    print("ALL CHECKS PASSED")


if __name__ == "__main__":
    main()

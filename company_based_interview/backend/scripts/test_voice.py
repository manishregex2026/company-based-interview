"""Round-trip voice test: text -> speech (Sarvam) -> text (OpenAI).

Run:  uv run --no-sync python -m backend.scripts.test_voice
"""
from pathlib import Path

from backend.services.voice_service import synthesize_speech, transcribe_audio

SENTENCE = "A star schema keeps one central fact table connected to flat dimension tables."
OUT = Path("voice_test.wav")


def main() -> None:
    audio = synthesize_speech(SENTENCE)
    OUT.write_bytes(audio)
    print(f"TTS ok: {len(audio)} bytes saved to {OUT}")

    text = transcribe_audio(audio, "voice_test.wav", "audio/wav")
    print(f"STT result: {text!r}")

    expected = {"star", "schema", "fact", "table", "dimension"}
    found = {w for w in expected if w in text.lower()}
    assert len(found) >= 4, f"Transcript is too far from the original, matched only {sorted(found)}"
    print("ALL CHECKS PASSED")


if __name__ == "__main__":
    main()

"""Standalone voice endpoints (dev tools). The live interview will call the same service."""
from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

from backend.services.voice_service import VoiceError, synthesize_speech, transcribe_audio

router = APIRouter(prefix="/voice", tags=["voice"])


class SpeakRequest(BaseModel):
    text: str = Field(min_length=1, max_length=2500)


@router.post("/transcribe")
async def transcribe(file: UploadFile = File(...)) -> dict:
    audio = await file.read()
    try:
        text = transcribe_audio(audio, file.filename or "answer.webm", file.content_type or "audio/webm")
    except VoiceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"text": text}


@router.post("/speak")
def speak(body: SpeakRequest) -> Response:
    try:
        audio = synthesize_speech(body.text)
    except VoiceError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return Response(content=audio, media_type="audio/wav")

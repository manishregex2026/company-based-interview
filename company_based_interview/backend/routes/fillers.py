"""Filler phrase clips for the interview page (see services/filler_service.py). Audio is served from RAM, never cached."""
import re

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from backend.services import filler_service

router = APIRouter(prefix="/interview-voice", tags=["interview-voice"])
_ID = re.compile(r"^(ack|think)\d{1,2}$")


@router.get("/fillers")
def list_fillers() -> dict:
    return filler_service.listing()


@router.get("/fillers/{clip_id}.wav")
def get_filler(clip_id: str) -> Response:
    clip = filler_service.get_clip(clip_id) if _ID.match(clip_id) else None
    if clip is None:
        raise HTTPException(status_code=404, detail="Clip not found.")
    return Response(content=clip, media_type="audio/wav", headers={"Cache-Control": "no-store"})

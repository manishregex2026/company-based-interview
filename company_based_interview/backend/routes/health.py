from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.database.session import get_db

router = APIRouter(tags=["health"])


@router.get("/health")
def health(db: Session = Depends(get_db)) -> dict:
    """Checks whether both the server and the database are running."""
    db.execute(text("select 1"))
    return {"status": "ok", "database": "connected"}
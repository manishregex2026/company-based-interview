import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.database.session import get_db
from backend.models import Document
from backend.models.question_bank import Company
from backend.schemas.company import ImportResult
from backend.schemas.document import DocumentOut
from backend.services.document_import_service import ImportRejected, import_document
from backend.services.storage_service import save_pdf

router = APIRouter(prefix="/documents", tags=["documents"])


@router.post("/upload", response_model=DocumentOut, status_code=status.HTTP_201_CREATED)
async def upload_document(
    file: UploadFile = File(...),
    company_id: uuid.UUID = Form(...),
    db: Session = Depends(get_db),
):
    company = db.get(Company, company_id)
    if company is None or not company.is_active:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Company not found or inactive.")
    stored_path, size = await save_pdf(file, company.name)
    doc = Document(
        original_filename=Path(file.filename or "document.pdf").name[:255],
        stored_path=stored_path,
        file_size_bytes=size,
        company_id=company_id,
    )
    db.add(doc)
    try:
        db.commit()
    except Exception:
        db.rollback()
        Path(stored_path).unlink(missing_ok=True)
        raise
    return doc


@router.get("", response_model=list[DocumentOut])
def list_documents(company_id: uuid.UUID | None = None, db: Session = Depends(get_db)):
    stmt = select(Document).order_by(Document.created_at.desc())
    if company_id is not None:
        stmt = stmt.where(Document.company_id == company_id)
    return db.scalars(stmt).all()


@router.get("/{document_id}", response_model=DocumentOut)
def get_document(document_id: uuid.UUID, db: Session = Depends(get_db)):
    doc = db.get(Document, document_id)
    if not doc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found.")
    return doc


@router.post("/{document_id}/import", response_model=ImportResult)
def import_document_questions(document_id: uuid.UUID, db: Session = Depends(get_db)):
    doc = db.get(Document, document_id)
    if not doc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found.")
    try:
        report = import_document(db, doc)
        db.commit()
    except ImportRejected as exc:
        db.rollback()
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"This PDF layout is not supported by the parser: {exc}",
        )
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc))
    except Exception:
        db.rollback()
        raise
    return report

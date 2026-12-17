"""Parses a PDF and saves it to the DB (unique questions only, status=pending).

    uv run python -m backend.scripts.import_pdf <pdf_path> --company "Company Name" [--dry-run]
--dry-run: does everything, then rolls back (nothing is saved) and only shows the summary.
"""
import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from backend.core.config import Settings
from backend.models.enums import DocumentStatus, JobStatus
from backend.models.question_bank import Document, ExtractionJob, JobRole, Question, question_job_roles
from backend.services.company_service import get_or_create_company
from backend.services.import_service import import_parsed
from backend.services.pdf_service import extract_pages
from backend.services.table_parser import parse_pages


def main(pdf_path: str, company_name: str, dry_run: bool) -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    result = parse_pages(extract_pages(pdf_path))
    print(f"Parsed: roles={len(result.roles)} raw={result.raw_count} "
          f"duplicates_skipped={result.duplicates_skipped} unique={len(result.questions)}")
    if result.warnings:
        print("Parser warnings found, import stopped:")
        for w in result.warnings:
            print("  !", w)
        raise SystemExit(1)

    engine = create_engine(Settings().DATABASE_URL)
    with Session(engine) as db:
        company, company_created = get_or_create_company(db, company_name)
        print(f"Company: {company.name} ({'new' if company_created else 'existing'})")
        doc = db.scalar(select(Document).where(Document.stored_path.like(f"%{Path(pdf_path).name}")))
        job = None
        if doc is not None:
            job = ExtractionJob(
                document_id=doc.id, status=JobStatus.RUNNING, started_at=datetime.now(timezone.utc)
            )
            db.add(job)
            db.flush()
            print(f"Document found: {doc.original_filename}")
            if doc.company_id not in (None, company.id):
                raise SystemExit("This PDF is already linked to another company.")
            doc.company_id = company.id
        else:
            print("Note: this PDF was not found in the documents table, so questions will not be linked to a document.")

        summary = import_parsed(
            db, result,
            document_id=doc.id if doc else None,
            extraction_job_id=job.id if job else None,
            company_id=company.id,
        )

        if job is not None:
            job.status = JobStatus.COMPLETED
            job.questions_found = summary.questions_added
            job.finished_at = datetime.now(timezone.utc)
            doc.status = DocumentStatus.DONE

        print("\n===== IMPORT SUMMARY =====")
        print(f"Roles created / updated : {summary.roles_created} / {summary.roles_updated}")
        print(f"Questions added         : {summary.questions_added}")
        print(f"Already in DB (skipped) : {summary.questions_existing}")
        print(f"Role links added        : {summary.links_added}")
        if summary.unknown_roles:
            print(f"Unknown role codes      : {summary.unknown_roles}")

        total_roles = db.scalar(select(func.count()).select_from(JobRole))
        total_q = db.scalar(select(func.count()).select_from(Question))
        total_links = db.scalar(select(func.count()).select_from(question_job_roles))
        print(f"\nDB totals (is transaction me): roles={total_roles} questions={total_q} links={total_links}")

        if dry_run:
            db.rollback()
            print("\nDRY RUN: rolled back, nothing was saved to the DB.")
        else:
            db.commit()
            print("\nSaved to DB.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Import a company PDF into the question bank.")
    parser.add_argument("pdf_path")
    parser.add_argument("--company", required=True, help="company name, created if it does not exist")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    main(args.pdf_path, args.company, args.dry_run)

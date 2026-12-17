"""Dry run: extracts questions, roles and domains from a PDF using Groq. Nothing is saved to the DB.

Chalane ka tarika (project root se):
    uv run python -m backend.scripts.dry_run_extract <pdf_path> [max_chunks]
If max_chunks is not given, all chunks are processed. Results are saved to questions.json and questions.txt.
"""
import json
import logging
import sys
from collections import Counter

from backend.core.config import settings
from backend.services.extraction_service import Context, dedupe, extract_from_chunk
from backend.services.llm_service import list_models
from backend.services.pdf_service import chunk_pages, extract_pages


def main(pdf_path: str, max_chunks: int) -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows cp1252 crash se bachav
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s: %(message)s")

    if not settings.GROQ_API_KEY:
        raise SystemExit("GROQ_API_KEY is not set in .env.")
    if not settings.GROQ_MODEL:
        print("GROQ_MODEL is empty in .env. Models available on this account:")
        for model_id in list_models("groq"):
            print("  ", model_id)
        raise SystemExit("Pick one of these and set GROQ_MODEL=<name> in .env.")

    chunks = chunk_pages(extract_pages(pdf_path))
    if max_chunks:
        chunks = chunks[:max_chunks]
    print(f"Model: {settings.GROQ_MODEL} | {len(chunks)} chunks to process...\n")

    context = Context()
    raw_questions = []
    for i, chunk in enumerate(chunks, 1):
        found, context = extract_from_chunk(chunk.text, context)
        raw_questions.extend(found)
        print(f"chunk {i}/{len(chunks)} (pages {chunk.pages}): {len(found)} questions"
              f" | roles={context.roles} | domain={context.domain}", flush=True)

    unique = dedupe(raw_questions)

    with open("questions.json", "w", encoding="utf-8") as f:
        json.dump([q.model_dump() for q in unique], f, ensure_ascii=False, indent=2)
    with open("questions.txt", "w", encoding="utf-8") as f:
        for n, q in enumerate(unique, 1):
            f.write(f"{n}. [{q.domain}] [{', '.join(q.roles)}] {q.question_text}\n")

    print("\n===== SUMMARY =====")
    print(f"Raw questions   : {len(raw_questions)}")
    print(f"Unique questions: {len(unique)}")
    roles = Counter(r for q in unique for r in q.roles)
    domains = Counter(q.domain for q in unique if q.domain)
    print(f"\nRoles ({len(roles)}):")
    for name, count in roles.most_common():
        print(f"  {count:4d}  {name}")
    print(f"\nDomains ({len(domains)}):")
    for name, count in domains.most_common():
        print(f"  {count:4d}  {name}")
    print("\nSaved: questions.json, questions.txt")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Usage: python -m backend.scripts.dry_run_extract <pdf_path> [max_chunks]")
    main(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 0)
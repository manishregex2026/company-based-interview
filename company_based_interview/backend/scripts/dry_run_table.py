import json
import sys
from collections import Counter
from dataclasses import asdict

from backend.services.pdf_service import extract_pages
from backend.services.table_parser import parse_pages


def main(pdf_path: str) -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    result = parse_pages(extract_pages(pdf_path))
    unique = result.questions

    with open("roles.json", "w", encoding="utf-8") as f:
        json.dump([asdict(r) for r in result.roles], f, ensure_ascii=False, indent=2)
    with open("questions.json", "w", encoding="utf-8") as f:
        json.dump([asdict(q) for q in unique], f, ensure_ascii=False, indent=2)
    with open("questions.txt", "w", encoding="utf-8") as f:
        for n, q in enumerate(unique, 1):
            f.write(f"{n}. [{q.domain}] [{q.difficulty}] [{', '.join(q.roles)}] [{q.round}] {q.question_text}\n")

    per_role = Counter(code for q in unique for code in q.roles)
    print("===== ROLES =====")
    for r in result.roles:
        print(f"p{r.page:<3} {per_role.get(r.code, 0):3d} q | {r.name} | {r.code} | band {r.band} | "
              f"{r.level} | {r.ctc_min_lpa}-{r.ctc_max_lpa} LPA | exp {r.details.get('EXPERIENCE')}")
    print(f"\nQuestions with role 'ALL': {per_role.get('ALL', 0)}")

    print("\n===== SUMMARY =====")
    print(f"Roles               : {len(result.roles)}")
    print(f"Raw rows in PDF     : {result.raw_count}")
    print(f"Duplicates skipped  : {result.duplicates_skipped}")
    print(f"Unique (to be saved): {len(unique)}")
    print("Difficulty          :", dict(Counter(q.difficulty for q in unique)))
    print("Rounds              :", dict(Counter(q.round for q in unique)))
    print("\nDomains:")
    for name, count in Counter(q.domain for q in unique).most_common():
        print(f"  {count:4d}  {name}")
    print(f"\nWarnings: {len(result.warnings)}")
    for w in result.warnings:
        print("  !", w)
    print("\nSaved: roles.json, questions.json, questions.txt")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Usage: python -m backend.scripts.dry_run_table <pdf_path>")
    main(sys.argv[1])

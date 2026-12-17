"""One-time migration: companies table and company_id columns. Safe to run more than once.

Existing data is assigned to the company "Microsoft".

Run:  uv run python -m backend.scripts.migrate_companies
"""
from sqlalchemy import create_engine, text

from backend.core.config import settings

MICROSOFT = "(SELECT id FROM companies WHERE slug = 'microsoft')"

STATEMENTS = [
    """
    CREATE TABLE IF NOT EXISTS companies (
        id uuid PRIMARY KEY,
        name varchar(120) NOT NULL UNIQUE,
        slug varchar(60) NOT NULL UNIQUE,
        is_active boolean NOT NULL DEFAULT true,
        created_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    """
    INSERT INTO companies (id, name, slug, is_active)
    SELECT gen_random_uuid(), 'Microsoft', 'microsoft', true
    WHERE NOT EXISTS (SELECT 1 FROM companies WHERE slug = 'microsoft')
    """,
    "ALTER TABLE job_roles ADD COLUMN IF NOT EXISTS company_id uuid REFERENCES companies(id)",
    "ALTER TABLE questions ADD COLUMN IF NOT EXISTS company_id uuid REFERENCES companies(id)",
    "ALTER TABLE documents ADD COLUMN IF NOT EXISTS company_id uuid REFERENCES companies(id)",
    f"UPDATE job_roles SET company_id = {MICROSOFT} WHERE company_id IS NULL",
    f"UPDATE questions SET company_id = {MICROSOFT} WHERE company_id IS NULL",
    f"UPDATE documents SET company_id = {MICROSOFT} WHERE company_id IS NULL",
    "ALTER TABLE job_roles ALTER COLUMN company_id SET NOT NULL",
    "ALTER TABLE questions ALTER COLUMN company_id SET NOT NULL",
    "ALTER TABLE job_roles DROP CONSTRAINT IF EXISTS job_roles_name_key",
    "ALTER TABLE job_roles DROP CONSTRAINT IF EXISTS uq_job_roles_code",
    "DROP INDEX IF EXISTS uq_job_roles_code",
    "ALTER TABLE questions DROP CONSTRAINT IF EXISTS uq_questions_text_hash",
    "DROP INDEX IF EXISTS uq_questions_text_hash",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_job_roles_company_name ON job_roles (company_id, name)",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_job_roles_company_code ON job_roles (company_id, code)",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_questions_company_text_hash ON questions (company_id, text_hash)",
    "CREATE INDEX IF NOT EXISTS ix_job_roles_company_id ON job_roles (company_id)",
    "CREATE INDEX IF NOT EXISTS ix_questions_company_id ON questions (company_id)",
    "CREATE INDEX IF NOT EXISTS ix_documents_company_id ON documents (company_id)",
]

SUMMARY = """
SELECT c.name,
       (SELECT count(*) FROM job_roles r WHERE r.company_id = c.id) AS roles,
       (SELECT count(*) FROM questions q WHERE q.company_id = c.id) AS questions
FROM companies c ORDER BY c.name
"""


def main() -> None:
    engine = create_engine(settings.DATABASE_URL)
    with engine.begin() as conn:
        for statement in STATEMENTS:
            conn.execute(text(statement))
        rows = conn.execute(text(SUMMARY)).all()
    print("Migration done.")
    for name, roles, questions in rows:
        print(f"  {name}: {roles} roles, {questions} questions")


if __name__ == "__main__":
    main()

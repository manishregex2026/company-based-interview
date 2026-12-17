"""Database migrations for the company-based interview feature.

WHERE TO PUT THIS FILE:   backend/database/migration.py

WHAT IT DOES
  * Runs when FastAPI starts and creates every table that is missing (13 tables + 3 views, all named cb_*).
  * Never drops anything on a normal start. It is safe to run on every start and from many workers.
  * Remembers what ran in the table cb_schema_migrations, so later changes are added as cb_002, cb_003 ...

WHY EVERY NAME STARTS WITH cb_
  Your other platform (the ER guide: interviews, interview_result, api_usage_logs ...) uses plain names.
  With the cb_ prefix nothing can clash, even if both live in the same schema.

HOW IT CONNECTS TO THE PLATFORM DATABASE LATER
  cb_interviews has a nullable column platform_interview_id. When the platform tables are in the same
  database, set PLATFORM_SCHEMA=ai_interview in .env (or run the `link-platform` command): the file then
  adds a real foreign key  cb_interviews.platform_interview_id -> <PLATFORM_SCHEMA>.interviews.interview_id
  (ON DELETE SET NULL). Nothing in the platform is changed. If the platform is in another database, the
  column simply stays a plain id.

COMMANDS (run from the project root)
  uv run python -m backend.database.migration status           # what is built, what is pending
  uv run python -m backend.database.migration upgrade          # same as what happens at startup
  uv run python -m backend.database.migration link-platform    # add the optional platform foreign key
  uv run python -m backend.database.migration reset            # DROP EVERYTHING in the schema, then rebuild
  uv run python -m backend.database.migration reset --yes      # same without the question

.env:  DATABASE_URL=...   DB_SCHEMA=public (default)   PLATFORM_SCHEMA=ai_interview (optional)
"""
import logging
import os
import re
import sys

from sqlalchemy import text

log = logging.getLogger("backend.migration")

LOCK_KEY = 7_340_001  # advisory lock number, so two workers never migrate at the same time

TABLES = (
    "cb_companies", "cb_documents", "cb_extraction_jobs", "cb_job_roles", "cb_questions",
    "cb_question_roles", "cb_package_configs", "cb_interviews", "cb_interview_configs",
    "cb_interview_questions", "cb_interview_results", "cb_interview_reports", "cb_api_usage_logs",
    "cb_closing_notes",
)
VIEWS = ("cb_v_interview_overview", "cb_v_question_answers", "cb_v_company_stats")

# --------------------------------------------------------------------------- cb_001
CB_001 = r"""
CREATE TABLE IF NOT EXISTS cb_companies (
    cb_company_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name        varchar(120) NOT NULL,
    slug        varchar(60)  NOT NULL,
    is_active   boolean      NOT NULL DEFAULT true,
    created_by  varchar(64),
    created_at  timestamptz  DEFAULT now(),
    updated_at  timestamptz  DEFAULT now(),
    CONSTRAINT uq_cb_companies_name UNIQUE (name),
    CONSTRAINT uq_cb_companies_slug UNIQUE (slug)
);

CREATE TABLE IF NOT EXISTS cb_documents (
    cb_document_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cb_company_id  uuid NOT NULL REFERENCES cb_companies (cb_company_id) ON DELETE RESTRICT,
    original_filename varchar(255) NOT NULL,
    stored_path       varchar(500) NOT NULL,
    file_size_bytes   bigint NOT NULL,
    page_count        int,
    status            varchar(20) NOT NULL DEFAULT 'uploaded',
    uploaded_by       varchar(64),
    created_at        timestamptz DEFAULT now(),
    updated_at        timestamptz DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_cb_documents_company ON cb_documents (cb_company_id);

CREATE TABLE IF NOT EXISTS cb_extraction_jobs (
    cb_extraction_job_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cb_document_id   uuid NOT NULL REFERENCES cb_documents (cb_document_id) ON DELETE CASCADE,
    status           varchar(20) NOT NULL DEFAULT 'pending',
    total_chunks     int NOT NULL DEFAULT 0,
    processed_chunks int NOT NULL DEFAULT 0,
    questions_found  int NOT NULL DEFAULT 0,
    error_message    text,
    started_at       timestamptz,
    finished_at      timestamptz,
    created_at       timestamptz DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_cb_extraction_jobs_document ON cb_extraction_jobs (cb_document_id);

CREATE TABLE IF NOT EXISTS cb_job_roles (
    cb_job_role_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cb_company_id  uuid NOT NULL REFERENCES cb_companies (cb_company_id) ON DELETE RESTRICT,
    name        varchar(120) NOT NULL,
    description text,
    is_active   boolean NOT NULL DEFAULT true,
    code        varchar(100),
    band        varchar(20),
    level       varchar(120),
    ctc_text    varchar(120),
    ctc_min_lpa numeric(6,2),
    ctc_max_lpa numeric(6,2),
    details     json,
    created_at  timestamptz DEFAULT now(),
    CONSTRAINT uq_cb_job_roles_id_company UNIQUE (cb_job_role_id, cb_company_id),
    CONSTRAINT ck_cb_job_roles_ctc CHECK (ctc_min_lpa IS NULL OR ctc_max_lpa IS NULL OR ctc_min_lpa <= ctc_max_lpa)
);
CREATE INDEX IF NOT EXISTS ix_cb_job_roles_company ON cb_job_roles (cb_company_id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_cb_job_roles_company_name_code
    ON cb_job_roles (cb_company_id, lower(name), COALESCE(code, ''));

CREATE TABLE IF NOT EXISTS cb_questions (
    cb_question_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cb_company_id  uuid NOT NULL REFERENCES cb_companies (cb_company_id) ON DELETE RESTRICT,
    cb_document_id uuid REFERENCES cb_documents (cb_document_id) ON DELETE SET NULL,
    cb_extraction_job_id uuid REFERENCES cb_extraction_jobs (cb_extraction_job_id) ON DELETE SET NULL,
    question_text text NOT NULL,
    ideal_answer  text,
    domain        varchar(120),
    round         varchar(30),
    leadership_principle varchar(100),
    difficulty    varchar(10),
    level         int,
    status        varchar(20) NOT NULL DEFAULT 'approved',
    source_page   int,
    text_hash     varchar(64) NOT NULL,
    rejection_reason text,
    reviewed_at   timestamptz,
    created_at    timestamptz DEFAULT now(),
    CONSTRAINT ck_cb_questions_level CHECK (level IS NULL OR level BETWEEN 1 AND 10)
);
CREATE INDEX IF NOT EXISTS ix_cb_questions_company_level ON cb_questions (cb_company_id, level);
CREATE INDEX IF NOT EXISTS ix_cb_questions_document ON cb_questions (cb_document_id);
CREATE INDEX IF NOT EXISTS ix_cb_questions_domain ON cb_questions (domain);
CREATE UNIQUE INDEX IF NOT EXISTS uq_cb_questions_company_hash ON cb_questions (cb_company_id, text_hash);

CREATE TABLE IF NOT EXISTS cb_question_roles (
    cb_question_id uuid NOT NULL REFERENCES cb_questions (cb_question_id) ON DELETE CASCADE,
    cb_job_role_id uuid NOT NULL REFERENCES cb_job_roles (cb_job_role_id) ON DELETE CASCADE,
    PRIMARY KEY (cb_question_id, cb_job_role_id)
);
CREATE INDEX IF NOT EXISTS ix_cb_question_roles_role ON cb_question_roles (cb_job_role_id);

CREATE TABLE IF NOT EXISTS cb_package_configs (
    cb_package_config_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name            varchar(120) NOT NULL,
    min_package_lpa numeric(6,2) NOT NULL,
    max_package_lpa numeric(6,2) NOT NULL,
    level           varchar(20),
    easy_pct        int NOT NULL,
    medium_pct      int NOT NULL,
    hard_pct        int NOT NULL,
    is_active       boolean NOT NULL DEFAULT true,
    created_at      timestamptz DEFAULT now(),
    CONSTRAINT uq_cb_package_configs_name UNIQUE (name),
    CONSTRAINT ck_cb_package_range CHECK (min_package_lpa <= max_package_lpa),
    CONSTRAINT ck_cb_package_pct CHECK (easy_pct + medium_pct + hard_pct = 100)
);

CREATE TABLE IF NOT EXISTS cb_interviews (
    cb_interview_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id        varchar(64) NOT NULL,                 -- candidate, owned by your LMS (no FK)
    cb_company_id  uuid NOT NULL,
    cb_job_role_id uuid NOT NULL,
    platform_interview_id uuid,                          -- optional link to the platform interviews table
    attempt_number int NOT NULL DEFAULT 1,
    domain         varchar(255),
    difficulty     varchar(255),
    num_questions  int,
    duration_minutes int,
    score          float,
    status         varchar(255) NOT NULL DEFAULT 'created',
    language       varchar(10) DEFAULT 'en',
    interview_mode varchar(20) NOT NULL DEFAULT 'company',
    total_time_seconds int,
    started_at     timestamptz,
    ended_at       timestamptz,
    created_at     timestamptz DEFAULT now(),
    updated_at     timestamptz DEFAULT now(),
    CONSTRAINT fk_cb_interviews_company FOREIGN KEY (cb_company_id)
        REFERENCES cb_companies (cb_company_id) ON DELETE RESTRICT,
    CONSTRAINT fk_cb_interviews_role_company FOREIGN KEY (cb_job_role_id, cb_company_id)
        REFERENCES cb_job_roles (cb_job_role_id, cb_company_id) ON DELETE RESTRICT,
    CONSTRAINT uq_cb_interviews_platform UNIQUE (platform_interview_id)
);
CREATE INDEX IF NOT EXISTS ix_cb_interviews_user ON cb_interviews (user_id);
CREATE INDEX IF NOT EXISTS ix_cb_interviews_company ON cb_interviews (cb_company_id);
CREATE INDEX IF NOT EXISTS ix_cb_interviews_role ON cb_interviews (cb_job_role_id);

CREATE TABLE IF NOT EXISTS cb_interview_configs (
    cb_interview_config_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cb_interview_id uuid NOT NULL REFERENCES cb_interviews (cb_interview_id) ON DELETE CASCADE,
    cb_package_config_id uuid REFERENCES cb_package_configs (cb_package_config_id) ON DELETE SET NULL,
    experience_years     numeric(4,1) NOT NULL,
    expected_package_lpa numeric(6,2),
    target_package_lpa   numeric(6,2),
    max_followups int NOT NULL DEFAULT 1,
    levels        varchar(20),
    easy_pct int, medium_pct int, hard_pct int,
    seed          int,
    created_at    timestamptz DEFAULT now(),
    CONSTRAINT uq_cb_interview_configs_interview UNIQUE (cb_interview_id)
);

CREATE TABLE IF NOT EXISTS cb_interview_questions (
    cb_interview_question_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cb_interview_id uuid NOT NULL REFERENCES cb_interviews (cb_interview_id) ON DELETE CASCADE,
    cb_question_id  uuid REFERENCES cb_questions (cb_question_id) ON DELETE SET NULL,
    parent_id       uuid,
    order_index     int NOT NULL,
    is_followup     boolean NOT NULL DEFAULT false,
    question_text   text NOT NULL,
    level           int,
    asked_at        timestamptz,
    created_at      timestamptz DEFAULT now(),
    CONSTRAINT uq_cb_interview_questions_id_interview UNIQUE (cb_interview_question_id, cb_interview_id),
    CONSTRAINT fk_cb_interview_questions_parent FOREIGN KEY (parent_id, cb_interview_id)
        REFERENCES cb_interview_questions (cb_interview_question_id, cb_interview_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_cb_interview_questions_order ON cb_interview_questions (cb_interview_id, order_index);
CREATE INDEX IF NOT EXISTS ix_cb_interview_questions_question ON cb_interview_questions (cb_question_id);

CREATE TABLE IF NOT EXISTS cb_interview_results (
    cb_interview_result_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cb_interview_id          uuid NOT NULL,
    cb_interview_question_id uuid NOT NULL,
    result_number int NOT NULL,
    user_answer   text,
    duration_sec  numeric(6,2),
    answered_at   timestamptz,
    score         numeric(4,2),
    answer_kind   varchar(30),
    covered_points json,
    missing_points json,
    needs_followup boolean NOT NULL DEFAULT false,
    followup_question text,
    reason        text,
    evaluation_json json,
    model_name    varchar(80),
    topic         varchar(255),
    real_latency_ms int,
    created_at    timestamptz DEFAULT now(),
    CONSTRAINT uq_cb_interview_results_question UNIQUE (cb_interview_question_id),
    CONSTRAINT fk_cb_interview_results_question FOREIGN KEY (cb_interview_question_id, cb_interview_id)
        REFERENCES cb_interview_questions (cb_interview_question_id, cb_interview_id) ON DELETE CASCADE,
    CONSTRAINT fk_cb_interview_results_interview FOREIGN KEY (cb_interview_id)
        REFERENCES cb_interviews (cb_interview_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_cb_interview_results_interview ON cb_interview_results (cb_interview_id, result_number);

CREATE TABLE IF NOT EXISTS cb_interview_reports (
    cb_interview_report_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cb_interview_id uuid NOT NULL REFERENCES cb_interviews (cb_interview_id) ON DELETE CASCADE,
    overall_score numeric(4,2) NOT NULL,
    topic_scores  json,
    strengths     json,
    weaknesses    json,
    summary       text,
    recommendation varchar(40),
    reply_latency json,
    created_at    timestamptz DEFAULT now(),
    CONSTRAINT uq_cb_interview_reports_interview UNIQUE (cb_interview_id)
);

CREATE TABLE IF NOT EXISTS cb_api_usage_logs (
    cb_api_usage_log_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cb_interview_id uuid REFERENCES cb_interviews (cb_interview_id) ON DELETE SET NULL,
    api_provider  varchar(255) NOT NULL,
    model_name    varchar(255),
    endpoint      varchar(255),
    function_called varchar(255),
    prompt_tokens int,
    completion_tokens int,
    total_tokens  int,
    response_time_ms float,
    cost_inr      numeric(10,4),
    status_code   int,
    success       boolean,
    error_message text,
    question_index int,
    extra_metadata json,
    created_at    timestamptz DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_cb_api_usage_logs_interview ON cb_api_usage_logs (cb_interview_id);

CREATE OR REPLACE VIEW cb_v_interview_overview AS
SELECT i.cb_interview_id, i.user_id, i.status, i.score AS interview_score, i.created_at,
       c.cb_company_id, c.name AS company_name,
       r.cb_job_role_id, r.name AS role_name, r.level AS role_level,
       cfg.experience_years, i.num_questions, i.duration_minutes,
       rep.overall_score, rep.recommendation
FROM cb_interviews i
JOIN cb_companies c ON c.cb_company_id  = i.cb_company_id
JOIN cb_job_roles r ON r.cb_job_role_id = i.cb_job_role_id
LEFT JOIN cb_interview_configs cfg ON cfg.cb_interview_id = i.cb_interview_id
LEFT JOIN cb_interview_reports rep ON rep.cb_interview_id = i.cb_interview_id;

CREATE OR REPLACE VIEW cb_v_question_answers AS
SELECT q.cb_interview_id, q.order_index, q.is_followup, q.question_text, q.level,
       r.user_answer, r.score, r.reason, r.covered_points, r.missing_points, r.real_latency_ms
FROM cb_interview_questions q
LEFT JOIN cb_interview_results r ON r.cb_interview_question_id = q.cb_interview_question_id;

CREATE OR REPLACE VIEW cb_v_company_stats AS
SELECT c.cb_company_id, c.name,
       (SELECT count(*) FROM cb_job_roles  x WHERE x.cb_company_id = c.cb_company_id) AS roles,
       (SELECT count(*) FROM cb_questions  x WHERE x.cb_company_id = c.cb_company_id) AS questions,
       (SELECT count(*) FROM cb_documents  x WHERE x.cb_company_id = c.cb_company_id) AS documents,
       (SELECT count(*) FROM cb_interviews x WHERE x.cb_company_id = c.cb_company_id) AS interviews
FROM cb_companies c;
"""

CB_002 = r"""
ALTER TABLE cb_interview_configs ADD COLUMN IF NOT EXISTS level varchar(20);

CREATE TABLE IF NOT EXISTS cb_closing_notes (
    cb_closing_note_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cb_interview_id uuid NOT NULL REFERENCES cb_interviews (cb_interview_id) ON DELETE CASCADE,
    text        text NOT NULL,
    created_at  timestamptz DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_cb_closing_notes_interview ON cb_closing_notes (cb_interview_id);

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'uq_cb_interview_questions_order'
                 AND conrelid = 'cb_interview_questions'::regclass) THEN
    ALTER TABLE cb_interview_questions
      ADD CONSTRAINT uq_cb_interview_questions_order UNIQUE (cb_interview_id, order_index);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_cb_interview_questions_followup'
                 AND conrelid = 'cb_interview_questions'::regclass) THEN
    ALTER TABLE cb_interview_questions
      ADD CONSTRAINT ck_cb_interview_questions_followup
      CHECK ((is_followup = false AND parent_id IS NULL) OR (is_followup = true AND parent_id IS NOT NULL));
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_cb_interview_results_score'
                 AND conrelid = 'cb_interview_results'::regclass) THEN
    ALTER TABLE cb_interview_results
      ADD CONSTRAINT ck_cb_interview_results_score CHECK (score IS NULL OR (score >= 0 AND score <= 10));
  END IF;
END $$;
"""

# Add later changes here as new entries, in order. Never edit an entry that has already run.
MIGRATIONS = [
    ("cb_001_create_company_based_tables", CB_001),
    ("cb_002_interview_runtime", CB_002),
]

# ----------------------------------------------------------------------------- helpers
def _schema() -> str:
    schema = os.getenv("DB_SCHEMA", "public")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", schema):
        raise ValueError(f"Bad DB_SCHEMA: {schema!r}")
    return schema


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _engine():
    try:
        from backend.database.session import engine  # the app's own engine
        return engine
    except Exception:  # run outside the app
        from sqlalchemy import create_engine
        try:
            from dotenv import load_dotenv
            load_dotenv()
        except ImportError:
            pass
        return create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)


def _begin(conn, schema: str) -> None:
    conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {_q(schema)}"))
    conn.execute(text(f"SET LOCAL search_path TO {_q(schema)}"))


def _ensure_tracking_table(conn) -> None:
    conn.exec_driver_sql(
        "CREATE TABLE IF NOT EXISTS cb_schema_migrations ("
        "version varchar(100) PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
    )



# Objects of the OLD layouts (no cb_ prefix). Used by fix_database.py. A table is only treated as legacy
# when it also has the column that proves it belongs to our old design, so the platform tables with the
# same name (interviews, interview_result, api_usage_logs) are never touched.
LEGACY_TABLES = {
    "companies": None, "documents": None, "extraction_jobs": None, "job_roles": None,
    "questions": None, "question_job_roles": None, "package_configs": None,
    "interview_sessions": None, "session_questions": None, "candidate_answers": None,
    "interview_evaluations": None, "closing_notes": None, "interview_configs": None,
    "interviews": "job_role_id", "interview_questions": None,
    "interview_result": "interview_question_id", "interview_reports": None,
    "api_usage_logs": "cost_inr",
}
LEGACY_ENUMS = ("document_status", "job_status", "question_status", "level", "session_status")


def legacy_objects(conn, schema: str):
    """Old-design tables and enum types that exist in the schema. Returns (tables, enums)."""
    tables, enums = [], []
    for name, proof_column in LEGACY_TABLES.items():
        if not conn.execute(text("SELECT to_regclass(:n) IS NOT NULL"),
                            {"n": f"{_q(schema)}.{_q(name)}"}).scalar():
            continue
        if proof_column:
            ok = conn.execute(text(
                "SELECT 1 FROM information_schema.columns WHERE table_schema = :s "
                "AND table_name = :t AND column_name = :c"),
                {"s": schema, "t": name, "c": proof_column}).scalar()
            if not ok:
                continue  # same name, but it is not ours (platform table): leave it alone
        tables.append(name)
    for e in LEGACY_ENUMS:
        if conn.execute(text(
                "SELECT 1 FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace "
                "WHERE n.nspname = :s AND t.typname = :e AND t.typtype = 'e'"),
                {"s": schema, "e": e}).scalar():
            enums.append(e)
    return tables, enums

# --------------------------------------------------------------------------- public API
def upgrade(engine=None) -> list:
    """Create what is missing. Returns the versions applied now. Safe to call on every start."""
    engine = engine or _engine()
    schema = _schema()
    applied = []
    with engine.begin() as conn:  # one transaction: all or nothing
        conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": LOCK_KEY})
        _begin(conn, schema)
        _ensure_tracking_table(conn)
        done = {r[0] for r in conn.execute(text("SELECT version FROM cb_schema_migrations"))}
        for version, sql in MIGRATIONS:
            if version in done:
                continue
            conn.exec_driver_sql(sql)
            conn.execute(text("INSERT INTO cb_schema_migrations(version) VALUES (:v)"), {"v": version})
            applied.append(version)
        # Self-heal: if a table was dropped by hand, build it again. Every migration is written with
        # IF NOT EXISTS / OR REPLACE, so running them again is harmless. Keep it that way for cb_002+.
        missing = [t for t in TABLES if not conn.execute(
            text("SELECT to_regclass(:n) IS NOT NULL"), {"n": f"{_q(schema)}.{_q(t)}"}).scalar()]
        if missing and not applied:
            for _, sql in MIGRATIONS:
                conn.exec_driver_sql(sql)
            applied.append("repair:" + ",".join(missing))
        legacy_t, legacy_e = legacy_objects(conn, schema)
        if legacy_t or legacy_e:
            log.warning("Old-layout tables still exist (%s). They are not used. "
                        "Run:  uv run python fix_database.py", ", ".join(legacy_t + legacy_e))
    if applied:
        log.info("Migrations applied: %s", ", ".join(applied))
    platform = os.getenv("PLATFORM_SCHEMA", "").strip()
    if platform:
        link_platform(engine, platform)
    return applied


def link_platform(engine=None, platform_schema: str = "") -> bool:
    """Add the real foreign key to the platform interviews table, if that table exists. Idempotent."""
    engine = engine or _engine()
    schema = _schema()
    platform_schema = platform_schema or os.getenv("PLATFORM_SCHEMA", "ai_interview")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", platform_schema):
        raise ValueError(f"Bad PLATFORM_SCHEMA: {platform_schema!r}")
    with engine.begin() as conn:
        _begin(conn, schema)
        has_table = conn.execute(text(
            "SELECT 1 FROM information_schema.columns WHERE table_schema = :s "
            "AND table_name = 'interviews' AND column_name = 'interview_id' AND data_type = 'uuid'"
        ), {"s": platform_schema}).scalar()
        if not has_table:
            log.warning("Platform table %s.interviews not found: link skipped.", platform_schema)
            return False
        exists = conn.execute(text(
            "SELECT 1 FROM pg_constraint WHERE conname = 'fk_cb_interviews_platform' "
            "AND conrelid = to_regclass(:t)"), {"t": f"{_q(schema)}.cb_interviews"}).scalar()
        if exists:
            return True
        conn.exec_driver_sql(
            "ALTER TABLE cb_interviews ADD CONSTRAINT fk_cb_interviews_platform "
            "FOREIGN KEY (platform_interview_id) "
            f"REFERENCES {_q(platform_schema)}.interviews (interview_id) ON DELETE SET NULL"
        )
    log.info("Linked cb_interviews.platform_interview_id -> %s.interviews", platform_schema)
    return True


def status(engine=None) -> dict:
    engine = engine or _engine()
    schema = _schema()
    with engine.connect() as conn:
        def exists(name):
            return bool(conn.execute(text("SELECT to_regclass(:n) IS NOT NULL"),
                                     {"n": f"{_q(schema)}.{_q(name)}"}).scalar())
        done = []
        if exists("cb_schema_migrations"):
            done = [r[0] for r in conn.execute(text(
                f"SELECT version FROM {_q(schema)}.cb_schema_migrations ORDER BY applied_at"))]
        return {
            "schema": schema,
            "applied": done,
            "pending": [v for v, _ in MIGRATIONS if v not in done],
            "tables_missing": [t for t in TABLES if not exists(t)],
        }


def reset(engine=None) -> None:
    """DROP every table, view, sequence and enum type in the schema, then rebuild. Destroys all data."""
    engine = engine or _engine()
    schema = _schema()
    with engine.begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": LOCK_KEY})
        _begin(conn, schema)
        objs = conn.execute(text(
            "SELECT c.relname, c.relkind FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = :s AND c.relkind IN ('r','p','v','m','f','S') "
            "AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.deptype = 'e') "
            "AND NOT (c.relkind = 'S' AND EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid "
            "AND d.deptype IN ('a','i')))"), {"s": schema}).fetchall()
        kinds = {"r": "TABLE", "p": "TABLE", "f": "FOREIGN TABLE", "v": "VIEW", "m": "MATERIALIZED VIEW", "S": "SEQUENCE"}
        for name, kind in objs:
            conn.execute(text(f"DROP {kinds[kind]} IF EXISTS {_q(schema)}.{_q(name)} CASCADE"))
        for (t,) in conn.execute(text(
                "SELECT t.typname FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace "
                "WHERE n.nspname = :s AND t.typtype = 'e' "
                "AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = t.oid AND d.deptype = 'e')"),
                {"s": schema}).fetchall():
            conn.execute(text(f"DROP TYPE IF EXISTS {_q(schema)}.{_q(t)} CASCADE"))
        log.warning("Dropped %d objects in schema %s", len(objs), schema)
    upgrade(engine)


def run_migrations() -> None:
    """Call this once when the app starts. Never raises away silently: a failed migration stops the start."""
    upgrade()


# -------------------------------------------------------------------------------- CLI
def _main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "status":
        print(status())
    elif cmd == "upgrade":
        print("applied now:", upgrade() or "nothing (already up to date)")
        print(status())
    elif cmd == "link-platform":
        print("linked:", link_platform())
    elif cmd == "reset":
        eng = _engine()
        if "--yes" not in sys.argv:
            with eng.connect() as c:
                db = c.execute(text("SELECT current_database()")).scalar()
            print(f"This DROPS EVERYTHING in schema '{_schema()}' of database '{db}' and rebuilds it.")
            if input(f"Type the database name ({db}) to continue: ").strip() != db:
                raise SystemExit("Cancelled. Nothing changed.")
        reset(eng)
        print(status(eng))
    else:
        raise SystemExit("Commands: status | upgrade | link-platform | reset [--yes]")


if __name__ == "__main__":
    _main()
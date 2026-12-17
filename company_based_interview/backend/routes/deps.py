import backend.database.session as _session_module

_existing = next(
    (getattr(_session_module, n) for n in ("get_db", "get_session", "get_database") if hasattr(_session_module, n)),
    None,
)

if _existing is not None:
    get_db = _existing
else:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from backend.core.config import Settings

    _engine = create_engine(Settings().DATABASE_URL, pool_pre_ping=True)
    _SessionLocal = sessionmaker(bind=_engine, autoflush=False, expire_on_commit=False)

    def get_db():
        db = _SessionLocal()
        try:
            yield db
        finally:
            db.close()

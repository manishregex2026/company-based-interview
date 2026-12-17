
import backend.models  # noqa: F401  (importing the models registers them on Base.metadata)
from backend.database.base import Base
from backend.database.session import engine


def init_db() -> None:
    Base.metadata.create_all(bind=engine)
    print("Tables ready:", ", ".join(sorted(Base.metadata.tables)))


if __name__ == "__main__":
    init_db()
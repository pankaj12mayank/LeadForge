from __future__ import annotations

from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.config import settings

engine = create_engine(
    settings.DATABASE_URL,
    pool_size=settings.DB_POOL_SIZE,
    max_overflow=10,
    pool_pre_ping=True,
    future=True,
)

SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)


class Base(DeclarativeBase):
    pass


def ensure_schema_updates(bind=None) -> None:
    """Idempotently ensure incremental columns exist on existing databases."""
    target = bind or engine
    try:
        with target.begin() as conn:
            conn.execute(
                text(
                    "ALTER TABLE payments "
                    "ADD COLUMN IF NOT EXISTS plan_id INTEGER REFERENCES plans(id) ON DELETE SET NULL"
                )
            )
            conn.execute(
                text(
                    "ALTER TABLE plans "
                    "ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT TRUE"
                )
            )
            conn.execute(
                text(
                    "ALTER TABLE plans "
                    "ADD COLUMN IF NOT EXISTS sort_order INTEGER NOT NULL DEFAULT 0"
                )
            )
    except Exception:
        # Table may not exist yet before Base.metadata.create_all / alembic upgrade.
        pass


def database_status() -> tuple[bool, str]:
    """Return ``(reachable, one_line_reason)`` for the configured database.

    Used at web startup so an embedded worker is not launched against a dead
    connection, where it would only emit full tracebacks on every poll.
    """
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True, ""
    except Exception as exc:  # noqa: BLE001
        lines = str(exc).strip().splitlines()
        return False, lines[0] if lines else type(exc).__name__


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

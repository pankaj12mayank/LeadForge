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
    except Exception:
        # Table may not exist yet before Base.metadata.create_all / alembic upgrade.
        pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

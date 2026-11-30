"""Database-backed sliding-window rate limiting.

Shared across web workers because events live in Postgres, not process memory.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.models import RateLimitEvent


def check_rate_limit(
    db: Session,
    key: str,
    limit: int,
    window_seconds: int = 3600,
) -> bool:
    """Return True when the request is allowed, False when the window is full."""
    if limit <= 0:
        return False
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(seconds=window_seconds)
    db.query(RateLimitEvent).filter(RateLimitEvent.created_at < cutoff).delete(
        synchronize_session=False
    )
    used = (
        db.query(RateLimitEvent)
        .filter(RateLimitEvent.key == key, RateLimitEvent.created_at >= cutoff)
        .count()
    )
    if used >= limit:
        db.commit()
        return False
    db.add(RateLimitEvent(key=key, created_at=now))
    db.commit()
    return True


def client_key(request, prefix: str) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    ip = forwarded.split(",")[0].strip() if forwarded else (request.client.host if request.client else "unknown")
    return f"{prefix}:{ip}"

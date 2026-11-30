"""Database-backed sliding-window rate limiting.

Shared across web workers because events live in Postgres, not process memory.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models import RateLimitEvent


def rate_limit_state(
    db: Session,
    key: str,
    limit: int,
    window_seconds: int = 3600,
) -> tuple[bool, int]:
    """Return ``(allowed, retry_after_seconds)`` for a sliding window."""
    if limit <= 0:
        return False, window_seconds
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(seconds=window_seconds)
    db.query(RateLimitEvent).filter(RateLimitEvent.created_at < cutoff).delete(
        synchronize_session=False
    )
    current = db.query(RateLimitEvent).filter(
        RateLimitEvent.key == key,
        RateLimitEvent.created_at >= cutoff,
    )
    used = current.count()
    if used >= limit:
        oldest = db.query(func.min(RateLimitEvent.created_at)).filter(
            RateLimitEvent.key == key,
            RateLimitEvent.created_at >= cutoff,
        ).scalar()
        retry = window_seconds
        if oldest is not None:
            remaining = (oldest + timedelta(seconds=window_seconds) - now).total_seconds()
            retry = max(1, min(window_seconds, math.ceil(remaining)))
        db.commit()
        return False, retry
    db.add(RateLimitEvent(key=key, created_at=now))
    db.commit()
    return True, 0


def check_rate_limit(
    db: Session,
    key: str,
    limit: int,
    window_seconds: int = 3600,
) -> bool:
    """Return True when the request is allowed, False when the window is full."""
    return rate_limit_state(db, key, limit, window_seconds)[0]


def client_key(request, prefix: str) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    ip = forwarded.split(",")[0].strip() if forwarded else (request.client.host if request.client else "unknown")
    return f"{prefix}:{ip}"

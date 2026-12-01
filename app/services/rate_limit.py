"""Database-backed sliding-window rate limiting.

Shared across web workers because events live in Postgres, not process memory.
"""

from __future__ import annotations

import ipaddress
import math
from datetime import datetime, timedelta, timezone

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.config import settings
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


def _trusted_proxies() -> list[ipaddress._BaseNetwork | ipaddress._BaseAddress]:
    raw = (getattr(settings, "TRUSTED_PROXY_CIDRS", "") or "").strip()
    if not raw:
        return []
    nets: list[ipaddress._BaseNetwork | ipaddress._BaseAddress] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            nets.append(ipaddress.ip_network(part, strict=False))
        except ValueError:
            try:
                nets.append(ipaddress.ip_address(part))
            except ValueError:
                continue
    return nets


def _is_trusted_proxy(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip.strip())
    except ValueError:
        return False
    for net in _trusted_proxies():
        if isinstance(net, (ipaddress.IPv4Network, ipaddress.IPv6Network)):
            if addr in net:
                return True
        elif addr == net:
            return True
    return False


def client_key(request, prefix: str) -> str:
    """Return a rate-limit key. Only trust X-Forwarded-For from configured proxies."""
    remote = request.client.host if request.client else "unknown"
    ip = remote
    forwarded = (request.headers.get("x-forwarded-for", "") or "").strip()
    if forwarded and _is_trusted_proxy(remote):
        # Walk right-to-left, skip trusted proxies, first untrusted is client.
        chain = [p.strip() for p in forwarded.split(",") if p.strip()]
        for candidate in reversed(chain):
            if not _is_trusted_proxy(candidate):
                ip = candidate
                break
        else:
            ip = chain[0] if chain else remote
    return f"{prefix}:{ip}"

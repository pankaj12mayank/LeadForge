"""API-key authentication for `/api/v1/*`.

The org is always derived from the key row, never from the request body, so a
key cannot be used to reach another workspace.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone

from fastapi import Depends, Header, HTTPException
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import ApiKey
from app.services import billing_state


@dataclass(frozen=True)
class ApiKeyContext:
    org_id: int
    key_id: int
    user_id: int | None
    prefix: str


def hash_api_key(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def require_api_key(
    x_api_key: str | None = Header(None, alias="X-API-Key"),
    db: Session = Depends(get_db),
) -> ApiKeyContext:
    if not x_api_key or not x_api_key.strip():
        raise HTTPException(status_code=401, detail="API key required")

    row = (
        db.query(ApiKey)
        .filter(ApiKey.key_hash == hash_api_key(x_api_key.strip()))
        .first()
    )
    if not row or row.revoked_at is not None:
        raise HTTPException(status_code=401, detail="Invalid API key")

    ent = billing_state.entitlements(row.org_id, db)
    if not ent["features"].get("api_access"):
        raise HTTPException(status_code=403, detail="API access is not included in this plan")

    row.last_used_at = datetime.now(timezone.utc)
    db.commit()
    return ApiKeyContext(
        org_id=row.org_id,
        key_id=row.id,
        user_id=row.created_by,
        prefix=row.prefix or "",
    )

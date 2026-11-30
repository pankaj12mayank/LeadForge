"""Tenant/global suppression filtering before delivery or export."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.models import SuppressionList

_KIND_FIELDS = {
    "email": ("email",),
    "linkedin": ("linkedin_url",),
    "domain": ("domain",),
    "phone": ("phone",),
    "name_company": ("name", "company"),
    "name": ("name",),
}


def normalize(kind: str, value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).strip().lower().split())
    if not text:
        return None
    if kind == "email":
        return text
    if kind == "linkedin":
        return text.rstrip("/")
    if kind == "domain":
        return text.replace("https://", "").replace("http://", "").replace("www.", "").split("/", 1)[0]
    return text


def candidate_values(lead: dict[str, Any]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for kind, fields in _KIND_FIELDS.items():
        parts = [str(lead.get(field) or "").strip() for field in fields]
        value = normalize(kind, " ".join(part for part in parts if part))
        if value:
            out.append((kind, value))
    return out


def is_suppressed(db: Session, org_id: int, lead: dict[str, Any]) -> bool:
    values = candidate_values(lead)
    if not values:
        return False
    now = datetime.now(timezone.utc)
    predicates = [
        (SuppressionList.kind == kind) & (SuppressionList.normalized_value == value)
        for kind, value in values
    ]
    return db.query(SuppressionList).filter(
        or_(SuppressionList.org_id == org_id, SuppressionList.org_id.is_(None)),
        or_(*predicates),
        or_(SuppressionList.expires_at.is_(None), SuppressionList.expires_at > now),
    ).first() is not None


def filter_leads(db: Session, org_id: int, leads: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    kept = [lead for lead in leads if not is_suppressed(db, org_id, lead)]
    return kept, len(leads) - len(kept)

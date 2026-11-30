"""Cost attribution for sourcing, enrichment and AI calls."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models import CostEvent

# Conservative per-call estimates. Provider invoices still remain the source of
# truth for finance; these values drive margin alerts inside the app.
SOURCE_COST_USD = {
    "apollo": 0.01,
    "tavily": 0.005,
    "serper": 0.003,
    "google_places": 0.01,
}


def record_cost(
    db: Session | None,
    *,
    provider: str,
    operation: str,
    cost_usd: float = 0.0,
    org_id: int | None = None,
    job_id: int | None = None,
    units: int = 1,
    success: bool = True,
    latency_ms: int | None = None,
    commit: bool = False,
) -> CostEvent | None:
    """Append a cost row. Caller controls commit so job writes stay atomic."""
    if db is None:
        return None
    event = CostEvent(
        org_id=org_id,
        job_id=job_id,
        provider=str(provider)[:64],
        operation=str(operation)[:64],
        units=max(1, int(units or 1)),
        cost_usd=max(0.0, float(cost_usd or 0.0)),
        success=bool(success),
        latency_ms=latency_ms,
    )
    db.add(event)
    if commit:
        db.commit()
    else:
        # Flush without committing so cost rows are immediately visible to the
        # same transaction and still roll back with the job on failure.
        db.flush()
    return event


def query_hash(value: Any) -> str:
    import hashlib
    import json

    payload = json.dumps(value, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def source_reference(lead: dict) -> str | None:
    raw = lead.get("raw") if isinstance(lead.get("raw"), dict) else {}
    for key in ("url", "link", "website", "item", "place_id", "lei", "id"):
        value = raw.get(key) or lead.get(key)
        if value:
            return str(value)
    return None


def summary(db: Session, *, org_id: int | None = None, since: datetime | None = None) -> dict[str, Any]:
    query = db.query(
        func.count(CostEvent.id),
        func.coalesce(func.sum(CostEvent.cost_usd), 0.0),
        func.coalesce(func.avg(CostEvent.cost_usd), 0.0),
    )
    if org_id is not None:
        query = query.filter(CostEvent.org_id == org_id)
    if since is not None:
        query = query.filter(CostEvent.created_at >= since)
    count, total, average = query.one()
    return {
        "events": int(count or 0),
        "total_usd": float(total or 0.0),
        "average_usd": float(average or 0.0),
    }

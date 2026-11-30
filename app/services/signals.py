"""Provenance-backed export signals and public proof counters.

Every value here is derived from persisted pipeline rows. Nothing is invented,
and no customer names or testimonials are fabricated.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models import Job, JobStatus, Lead, LeadProvenance, LeadVerification

_FRESH_DAYS = 7
_VALID_STATUSES = {"valid", "verified", "ok"}
_CHUNK = 500


def _chunks(items: list[int]):
    for i in range(0, len(items), _CHUNK):
        yield items[i:i + _CHUNK]


def _rows_for(db: Session, model, lead_ids: list[int]) -> list[Any]:
    out: list[Any] = []
    for chunk in _chunks(lead_ids):
        out.extend(db.query(model).filter(model.lead_id.in_(chunk)).all())
    return out


def lead_signal_map(db: Session | None, leads: list[Lead]) -> dict[int, dict[str, Any]]:
    """Return per-lead provenance/verification facts for export enrichment."""
    if not db or not leads:
        return {}
    ids = [lead.id for lead in leads if lead.id]
    provenance = _rows_for(db, LeadProvenance, ids)
    verifications = _rows_for(db, LeadVerification, ids)

    latest: dict[int, Any] = {}
    for row in provenance:
        current = latest.get(row.lead_id)
        if current is None or (row.captured_at or datetime.min.replace(tzinfo=timezone.utc)) > (
            current.captured_at or datetime.min.replace(tzinfo=timezone.utc)
        ):
            latest[row.lead_id] = row

    valid_counts: dict[int, int] = {}
    for row in verifications:
        if row.status in _VALID_STATUSES:
            valid_counts[row.lead_id] = valid_counts.get(row.lead_id, 0) + 1

    now = datetime.now(timezone.utc)
    result: dict[int, dict[str, Any]] = {}
    for lead_id in ids:
        row = latest.get(lead_id)
        captured = row.captured_at if row else None
        age_days: int | None = None
        if captured:
            if captured.tzinfo is None:
                captured = captured.replace(tzinfo=timezone.utc)
            age_days = max(0, int((now - captured).total_seconds() // 86400))
        fresh = age_days is not None and age_days <= _FRESH_DAYS
        verified = valid_counts.get(lead_id, 0) > 0
        if fresh and verified:
            label = "fresh+verified"
        elif fresh:
            label = "fresh"
        elif verified:
            label = "verified"
        else:
            label = "unverified"
        result[lead_id] = {
            "source_key": row.source_key if row else None,
            "source_type": row.source_type if row else None,
            "source_url": row.source_url if row else None,
            "query_hash": row.query_hash if row else None,
            "captured_at": captured.isoformat() if captured else "",
            "verified_fields": valid_counts.get(lead_id, 0),
            "signal_label": label,
            "signal_age_days": age_days,
        }
    return result


def proof_counters(db: Session) -> dict[str, Any]:
    """Non-sensitive, workspace-wide counters for the public proof page."""
    leads = int(db.query(func.count(Lead.id)).scalar() or 0)
    provenance = int(
        db.query(func.count(func.distinct(LeadProvenance.lead_id))).scalar() or 0
    )
    verified = int(
        db.query(func.count(func.distinct(LeadVerification.lead_id)))
        .filter(LeadVerification.status.in_(_VALID_STATUSES))
        .scalar() or 0
    )
    source_families = int(
        db.query(func.count(func.distinct(Lead.source)))
        .filter(Lead.source.isnot(None))
        .scalar() or 0
    )
    jobs_done = int(
        db.query(func.count(Job.id)).filter(Job.status == JobStatus.done).scalar() or 0
    )
    return {
        "leads": leads,
        "leads_with_provenance": provenance,
        "leads_with_verified_fields": verified,
        "source_families": source_families,
        "delivered_jobs": jobs_done,
        "provenance_pct": round(100 * provenance / leads, 1) if leads else 0.0,
        "verification_pct": round(100 * verified / leads, 1) if leads else 0.0,
        "export_formats": ["CSV", "XLSX"],
    }
